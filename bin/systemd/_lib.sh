# Shared by bin/systemd/*.sh (sourced). Motuz without docker: README, "Install (default:
# without Docker)".

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

log() { printf '\033[1m==> %s\033[0m\n' "$*"; }
warn() { printf '\033[0;33mWARNING: %s\033[0m\n' "$*" >&2; }
die() { printf '\033[0;31mERROR: %s\033[0m\n' "$*" >&2; exit 1; }

# The account's pinned rclone (bin/systemd/tools.sh): its own directory, made by install.sh,
# outside its home, which stays closed to the users, who run rclone through sudo. The
# sudoers rule, the units and MOTUZ_RCLONE name this path. Traefik and uv, which only the
# account runs, are in ~/.local/bin of its home.
TOOLS_DIR=/var/lib/motuz-runas

fetch_checked() { # url sha256 file
    curl -fsSL --retry 3 -o "$3" "$1" || die "download failed: $1"
    echo "$2  $3" | sha256sum -c --quiet - || die "SHA256 mismatch: $1"
}

# The account's configuration and data (the units use the same paths below %h)
# Filesystems the service account's home must not be on: it holds PostgreSQL, Redis and
# the systemd --user state, which need a local disk (locking, fsync, uid ownership)
NETWORK_FS_RE='^(nfs.*|cifs|smb.*|fuse.*|autofs|ceph|glusterfs|lustre|gpfs|beegfs|afs|9p|virtiofs|sshfs)$'

home_choice() { # fstype-of-/home same-filesystem(0|1) free-bytes-/home free-bytes-/var/lib
    # "home" if the account's home should go under /home: a local filesystem other than
    # /var/lib's with more free space; else "var"
    if [[ "$1" =~ $NETWORK_FS_RE ]] || [ -z "$1" ] || [ "$2" = 1 ] || [ "$3" -le "$4" ]; then
        echo var
    else
        echo home
    fi
}

default_home() { # account
    # The home of a new service account when install.sh gets no --home: /home/<account>
    # or /var/lib/<account> (home_choice). /home must exist and be local.
    local fstype same=0 home_free var_free
    [ -d /home ] || { echo "/var/lib/$1"; return; }
    fstype=$(findmnt -n -o FSTYPE --target /home 2>/dev/null) || fstype=""
    [ "$(findmnt -n -o TARGET --target /home 2>/dev/null)" != "$(findmnt -n -o TARGET --target /var/lib 2>/dev/null)" ] || same=1
    home_free=$(df --output=avail -B1 /home 2>/dev/null | tail -1 | tr -d ' ') || home_free=0
    var_free=$(df --output=avail -B1 /var/lib 2>/dev/null | tail -1 | tr -d ' ') || var_free=0
    if [ "$(home_choice "$fstype" "$same" "${home_free:-0}" "${var_free:-0}")" = home ]; then
        echo "/home/$1"
    else
        echo "/var/lib/$1"
    fi
}

motuz_paths() { # home
    CONFIG_DIR="$1/.config/motuz"
    SETTINGS="$CONFIG_DIR/motuz.env"
    SECRETS="$CONFIG_DIR/secrets.env"
    TRAEFIK_ENV="$CONFIG_DIR/traefik.env"
    BROKER_ENV="$CONFIG_DIR/broker.env"
    DATA_DIR="$1/data"
    PGDATA_DIR="$DATA_DIR/pg"
    CERTS_DIR="$DATA_DIR/certs"
    ACME_DIR="$DATA_DIR/traefik"
    CHECKOUT="$1/motuz"
    VENV="$CHECKOUT/venv"
    ACCOUNT_BIN="$1/.local/bin"
}

# Secrets of a fresh install; optional ones (empty = not configured) are added to an
# existing secrets.env when missing, like bin/_utils/optional_secrets.sh does for docker
REQUIRED_SECRETS="MOTUZ_FLASK_SECRET_KEY MOTUZ_DATABASE_PASSWORD MOTUZ_SMTP_PASSWORD MOTUZ_REDIS_PASSWORD MOTUZ_DATA_KEYS"
OPTIONAL_SECRETS="MOTUZ_ONEDRIVE_CLIENT_SECRET MOTUZ_GDRIVE_CLIENT_SECRET"

# A new random value for a required secret: 64 hex digits, or for MOTUZ_DATA_KEYS (the key
# that encrypts the credential columns of the database) `k1:<base64 of 32 random bytes>`
new_secret() { # key
    case "$1" in
        MOTUZ_DATA_KEYS) printf 'k1:%s' "$(openssl rand -base64 32)" ;;
        *) openssl rand -hex 32 ;;
    esac
}

# Value of KEY in a systemd EnvironmentFile (the subset these scripts write: KEY=value,
# KEY="..." with \" \\ escapes, KEY='...'); empty if missing. Never `source` these files:
# bash would expand $ and backquotes in secrets.
ENV_GET_PY=$(cat <<'EOF'
import sys
path, key = sys.argv[1], sys.argv[2]
value = ''
try:
    lines = open(path, encoding='utf-8').read().splitlines()
except FileNotFoundError:
    lines = []
for line in lines:
    line = line.strip()
    if not line or line.startswith(('#', ';')) or '=' not in line:
        continue
    k, v = line.split('=', 1)
    if k.strip() != key:
        continue
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] == "'":
        v = v[1:-1]
    elif len(v) >= 2 and v[0] == v[-1] == '"':
        out, i, s = [], 0, v[1:-1]
        while i < len(s):
            if s[i] == '\\' and i + 1 < len(s):
                i += 1
            out.append(s[i]); i += 1
        v = ''.join(out)
    value = v
sys.stdout.write(value)
EOF
)
env_get() { # file key
    python3 -I -S -c "$ENV_GET_PY" "$1" "$2"
}

# What root does with the account's files (install.sh): everything inside the account's
# tree is read and written AS THE ACCOUNT (runuser), never as root, because the account
# controls the names there: a symlink in ~/.config/motuz must not make root chown, read
# or overwrite a file elsewhere. The account's own privileges are all a symlink can reach.
account_env_get() { # file key (ACCOUNT)
    runuser -u "$ACCOUNT" -- python3 -I -S -c "$ENV_GET_PY" "$1" "$2"
}
# The value comes on stdin (written by bash's printf, a builtin), never as an argument:
# command lines are visible to every local user (ps), and values are often secrets
ENV_SET_PY=$(cat <<'EOF'
import os, sys, tempfile
path, key = sys.argv[1:3]
value = sys.stdin.read()
if '\n' in value or '\x00' in value:
    sys.exit('newline in ' + key)
line = key + '="' + value.replace('\\', '\\\\').replace('"', '\\"') + '"'
try:
    lines = open(path, encoding='utf-8').read().split('\n')
    if lines and lines[-1] == '':
        lines.pop()
    mode = os.stat(path).st_mode & 0o777
except FileNotFoundError:
    lines, mode = [], 0o600
# The first KEY= line is replaced, later ones (the last would win in systemd) are dropped
seen = [i for i, l in enumerate(lines) if l.startswith(key + '=')]
if seen:
    lines[seen[0]] = line
    lines = [l for i, l in enumerate(lines) if i not in seen[1:]]
else:
    lines.append(line)
fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.realpath(path)) or '.')
with os.fdopen(fd, 'w', encoding='utf-8') as f:
    f.write('\n'.join(lines) + '\n')
os.chmod(tmp, mode)
os.replace(tmp, os.path.realpath(path))
EOF
)
account_env_set() { # file key value (ACCOUNT)
    printf '%s' "$3" | runuser -u "$ACCOUNT" -- python3 -I -S -c "$ENV_SET_PY" "$1" "$2"
}
account_mkdir() { # mode dir... (ACCOUNT)
    local mode="$1"; shift
    runuser -u "$ACCOUNT" -- mkdir -p -m "$mode" "$@"
}
account_write() { # mode file < content (ACCOUNT): written by the account, mode applied to a new file
    runuser -u "$ACCOUNT" -- sh -c 'umask 077; cat > "$1" && chmod "$2" "$1"' _ "$2" "$1"
}

# A generated secret (openssl rand -hex 32) and a TCP port: the only shapes that may reach
# a psql meta-command, a PGPORT or a Redis ACL line made by root
valid_secret() { [[ "${1:-}" =~ ^[0-9a-f]{64}$ ]]; }
valid_port() { [[ "${1:-}" =~ ^[0-9]{1,5}$ ]] && [ "$1" -ge 1 ] && [ "$1" -le 65535 ]; }

# KEY="value" for a systemd EnvironmentFile (backslash and double quote escaped); the
# value goes through stdin, as in ENV_SET_PY
env_line() { # key value
    printf '%s' "$2" | python3 -I -S -c 'import sys; k, v = sys.argv[1], sys.stdin.read(); assert "\n" not in v and "\x00" not in v, "newline in " + k
print(k + "=\"" + v.replace("\\", "\\\\").replace("\"", "\\\"") + "\"")' "$1"
}

# Sets KEY in an EnvironmentFile (replaces the line or appends one); keeps the mode
env_set() { # file key value
    printf '%s' "$3" | python3 -I -S -c "$ENV_SET_PY" "$1" "$2" || die "invalid value for $2"
}

# Certificate files managed elsewhere (MOTUZ_TLS_CERT_FILE / MOTUZ_TLS_KEY_FILE, e.g. a
# certbot live directory): cert.crt and cert.key in the certificates directory become
# symlinks to them, so Traefik's configuration stays the same; regular files there are
# kept as *.old. The account must be able to read both (a group such as ssl-cert).
tls_files_link() { # certs dir, certificate file, key file
    local dir="$1" cert="$2" key="$3" name target
    for target in "$cert" "$key"; do
        case "$target" in /*) ;; *) die "MOTUZ_TLS_CERT_FILE and MOTUZ_TLS_KEY_FILE must be absolute paths, not $target" ;; esac
        [ -r "$target" ] || die "$(id -un) cannot read $target: give the account read access (e.g. a group such as ssl-cert, then restart its user manager: sudo systemctl restart user@$(id -u).service)"
    done
    tls_pair_matches "$cert" "$key" || die "$key is not the key of $cert"
    for name in cert.crt:"$cert" cert.key:"$key"; do
        target=${name#*:}; name=$dir/${name%%:*}
        [ ! -f "$name" ] || [ -L "$name" ] || mv "$name" "$name.old"
        [ "$(readlink "$name" 2>/dev/null)" = "$target" ] || ln -sfn "$target" "$name"
    done
}
tls_pair_matches() { # certificate file, key file
    [ "$(openssl x509 -noout -pubkey -in "$1" 2>/dev/null | sha256sum)" = "$(openssl pkey -pubout -in "$2" 2>/dev/null | sha256sum)" ] \
        && openssl x509 -noout -in "$1" 2>/dev/null
}

# motuz-cert-reload.path also watches the directories of external certificate files
cert_reload_dropin() { # units dir, certificate file, key file (both empty: no drop-in)
    local dir="$1/motuz-cert-reload.path.d"
    if [ -z "$2$3" ]; then
        rm -f "$dir/10-tls-files.conf"
        rmdir "$dir" 2>/dev/null || true
        return
    fi
    mkdir -p "$dir"
    { echo "# Generated by bin/systemd/deploy.sh (MOTUZ_TLS_CERT_FILE, MOTUZ_TLS_KEY_FILE)"
      echo "[Path]"
      printf 'PathChanged=%s\n' "$(dirname "$2")" "$(dirname "$3")" | sort -u; } > "$dir/10-tls-files.conf.new"
    mv "$dir/10-tls-files.conf.new" "$dir/10-tls-files.conf"
}

# Architecture names of the downloads
download_arch() {
    case "$(dpkg --print-architecture 2>/dev/null || uname -m)" in
        amd64|x86_64) echo amd64 ;;
        arm64|aarch64) echo arm64 ;;
        *) die "unsupported architecture $(uname -m) (amd64 and arm64 only)" ;;
    esac
}

# The distribution module bin/systemd/distro/<ID>.sh (ID from /etc/os-release): package
# installation, paths of PostgreSQL and Redis, the PAM stack, firewall hints
load_distro() {
    local module
    # shellcheck source=/dev/null
    . /etc/os-release
    module="$REPO_DIR/bin/systemd/distro/${ID:-unknown}.sh"
    [ -f "$module" ] || die "no support for ${PRETTY_NAME:-this distribution} (no $module); use the docker install"
    # shellcheck source=distro/ubuntu.sh
    source "$module"
    distro_supported || die "this install supports $DISTRO_NAME, found ${PRETTY_NAME:-unknown}; use the docker install"
}

# Where the database lives (README, "Why a private PostgreSQL cluster?"):
#   private   the account's own cluster ~/data/pg, run by the user unit motuz-postgres
#   system    the distribution's PostgreSQL service (install.sh --system-postgres)
#   external  another server (MOTUZ_DATABASE_HOST), nothing local
#   unset     a fresh install that has not chosen yet
# MOTUZ_DATABASE_MODE in motuz.env says it; installs made before that setting have none:
# a database host other than 127.0.0.1:5432 is external, an existing ~/data/pg private.
database_mode() { # settings file, pg data directory
    local mode host
    mode=$(env_get "$1" MOTUZ_DATABASE_MODE)
    case "$mode" in
        private|system|external) echo "$mode"; return ;;
        "") ;;
        *) die "MOTUZ_DATABASE_MODE=$mode in $1: use private, system or external" ;;
    esac
    host=$(env_get "$1" MOTUZ_DATABASE_HOST)
    if [ -n "$host" ] && [ "$host" != 127.0.0.1:5432 ]; then echo external
    elif [ -f "$2/PG_VERSION" ]; then echo private
    else echo unset
    fi
}

# Where the Celery broker lives: private (the user unit motuz-redis, config
# ~/.config/motuz/redis.conf) or system (the distribution's Redis service, install.sh
# --system-redis); MOTUZ_BROKER_MODE in motuz.env, else inferred like database_mode
broker_mode() { # settings file, config directory
    local mode
    mode=$(env_get "$1" MOTUZ_BROKER_MODE)
    case "$mode" in
        private|system) echo "$mode"; return ;;
        "") ;;
        *) die "MOTUZ_BROKER_MODE=$mode in $1: use private or system" ;;
    esac
    if [ -f "$2/redis.conf" ]; then echo private; else echo unset; fi
}

# Masks the distribution's own services that a private instance replaces (the
# distro modules' DISTRO_SERVICES); the PostgreSQL and Redis services of the system
# modes (DISTRO_PG_SERVICE, DISTRO_REDIS_SERVICE) are left alone. POSTGRES_MODE and
# REDIS_MODE are set by install.sh.
mask_private_services() {
    local unit
    for unit in $DISTRO_SERVICES; do
        [ "$unit" != "$DISTRO_PG_SERVICE" ] || [ "${POSTGRES_MODE:-private}" = private ] || continue
        [ "$unit" != "${DISTRO_REDIS_SERVICE:-}" ] || [ "${REDIS_MODE:-private}" = private ] || continue
        systemctl disable --now "$unit" >/dev/null 2>&1 || true
        systemctl mask "$unit" >/dev/null
    done
}

# Copies the user units, with the distribution's paths (@PG_BINDIR@, @REDIS_SERVER@).
# motuz-postgres.service and motuz-redis.service only in their private modes (any other
# mode removes them), and only then does anything depend on them: drop-ins make the
# target want them and the app and the worker require/want them, so a system or
# external database or broker can never make a unit start or wait for a missing service.
install_units() { # destination directory, database mode, broker mode
    local unit name svc mode kind dir
    for unit in "$REPO_DIR"/deployment/systemd/user/motuz*; do
        name=$(basename "$unit")
        [ "$name" != motuz-postgres.service ] || [ "$2" = private ] || continue
        [ "$name" != motuz-redis.service ] || [ "$3" = private ] || continue
        sed -e "s|@PG_BINDIR@|$PG_BINDIR|g" -e "s|@REDIS_SERVER@|$REDIS_SERVER|g" "$unit" > "$1/$name.new"
        chmod 644 "$1/$name.new"
        mv "$1/$name.new" "$1/$name"
    done
    for svc in "postgres:$2:Requires" "redis:$3:Wants"; do
        IFS=: read -r svc mode kind <<< "$svc"
        for name in motuz.target motuz-app.service motuz-celery.service; do
            dir="$1/$name.d"
            if [ "$mode" = private ]; then
                mkdir -p "$dir"
                { echo "# Generated by bin/systemd/deploy.sh (private $svc)"; echo "[Unit]"
                  if [ "$name" = motuz.target ]; then echo "Wants=motuz-$svc.service"
                  else echo "$kind=motuz-$svc.service"; echo "After=motuz-$svc.service"; fi; } > "$dir/10-$svc.conf"
            else
                rm -f "$dir/10-$svc.conf"
                rmdir "$dir" 2>/dev/null || true
            fi
        done
        [ "$mode" = private ] || rm -f "$1/motuz-$svc.service"
    done
}

# Row count of every table of the public schema, as "table|count" lines (to compare a
# database before and after a dump and restore)
COUNT_SQL="SELECT table_name, (xpath('/row/c/text()', query_to_xml(
    format('SELECT count(*) AS c FROM %I.%I', table_schema, table_name), false, true, '')))[1]::text
    FROM information_schema.tables WHERE table_schema = 'public' AND table_type = 'BASE TABLE' ORDER BY 1"

# Replaces the contents of a database that motuz_user owns (the system or an external
# PostgreSQL) with a pg_dump custom-format dump, as that role: no superuser is needed
restore_dump_over_tcp() { # host:port, user, password, database, dump file
    local host="${1%:*}" port="${1##*:}"
    PGPASSWORD="$3" psql -X -q -v ON_ERROR_STOP=1 -h "$host" -p "$port" -U "$2" -d "$4" \
        -c 'DROP SCHEMA public CASCADE' -c 'CREATE SCHEMA public' || return 1
    PGPASSWORD="$3" pg_restore -h "$host" -p "$port" -U "$2" -d "$4" --no-owner --no-privileges --exit-on-error "$5"
}

# Pinned versions (deployment/systemd/versions.env; rclone from the app Dockerfile)
load_versions() {
    # shellcheck source=../../deployment/systemd/versions.env
    source "$REPO_DIR/deployment/systemd/versions.env"
    local dockerfile="$REPO_DIR/deployment/docker/app/Dockerfile"
    RCLONE_RELEASES=$(sed -n 's/^ARG RCLONE_RELEASES=//p' "$dockerfile")
    RCLONE_VERSION=$(sed -n 's/^ARG RCLONE_VERSION=//p' "$dockerfile")
    RCLONE_SHA256_AMD64=$(sed -n 's/^ARG RCLONE_SHA256_AMD64=//p' "$dockerfile")
    RCLONE_SHA256_ARM64=$(sed -n 's/^ARG RCLONE_SHA256_ARM64=//p' "$dockerfile")
    [ -n "$RCLONE_VERSION" ] && [ -n "$RCLONE_SHA256_AMD64" ] || die "no rclone version in $dockerfile"
    [[ "$RCLONE_RELEASES" =~ ^https://[A-Za-z0-9./_-]+$ ]] || die "no https RCLONE_RELEASES in $dockerfile"
}

# The data mover's TCP settings (install.sh, /etc/sysctl.d/61-motuz-network.conf): send and
# receive buffers of up to 128 MiB, so one connection can fill a fast link with a long round
# trip (Ubuntu's 4 MiB send buffer allows 4 MiB / 70 ms = 0.5 Gb/s per connection), and BBR
# with the fq qdisc when the kernel has it. Never lowers what the machine already has.
network_tuning_conf() { # [/proc/sys, for tests]
    local sys="${1:-/proc/sys}" target=134217728 name value min def max
    echo "# Motuz (bin/systemd/install.sh): TCP buffers for fast links with long round trips"
    for name in net.core.rmem_max net.core.wmem_max; do
        value=$(cat "$sys/${name//.//}" 2>/dev/null || echo 0)
        [ "$value" -ge "$target" ] 2>/dev/null || value=$target
        echo "$name = $value"
    done
    for name in net.ipv4.tcp_rmem net.ipv4.tcp_wmem; do
        min=4096; def=131072; max=0
        read -r min def max 2>/dev/null < "$sys/${name//.//}" || true
        [ "$max" -ge "$target" ] 2>/dev/null || max=$target
        echo "$name = $min $def $max"
    done
    if grep -qw bbr "$sys/net/ipv4/tcp_available_congestion_control" 2>/dev/null; then
        echo "net.core.default_qdisc = fq"
        echo "net.ipv4.tcp_congestion_control = bbr"
    fi
}

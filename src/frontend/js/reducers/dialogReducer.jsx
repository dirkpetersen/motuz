import * as auth from 'actions/authActions.jsx';
import * as dialog from 'actions/dialogActions.jsx';
import * as api from 'actions/apiActions.jsx';
import * as upload from 'actions/uploadActions.jsx';

const initialState = {
    displayNewCopyJobDialog: false,
    newCopyJobDialogData: {
        source_cloud: {name: 'ERROR'},
        source_paths: ['ERROR'],
        destination_cloud: {name: 'ERROR'},
        destination_paths: ['ERROR'],
        owner: 'ERROR',
    },

    displayEditCopyJobDialog: false,
    editCopyJobDialogData: {},

    displayNewHashsumJobDialog: false,
    newHashsumJobDialogData: {
        source_cloud: {name: 'ERROR'},
        source_paths: ['ERROR'],
        destination_cloud: {name: 'ERROR'},
        destination_paths: ['ERROR'],
    },

    displayEditHashsumJobDialog: false,
    editHashsumJobDialogData: {},

    displayNewCloudConnectionDialog: false,
    newCloudConnectionDialogData: {},

    displayEditCloudConnectionDialog: false,
    editCloudConnectionDialogData: {},

    displayMkdirDialog: false,
    mkdirDialogData: {
        loading: false,
    },

    displayFileViewerDialog: false,
    // {host, connectionId, path, name, requestId, kind: 'text' | 'image' | 'markdown' |
    // 'document', mode: 'rendered' | 'source' (Markdown), switched: the mode was
    // changed, side, folder, index: the pane/folder/index the image viewer steps
    // Previous/Next over (utils/imageNeighbors.js)}; the viewers load the file themselves
    fileViewerDialogData: {},

    displaySettingsDialog: false,
    settingsDialogData: {},

    displayUploadConflictDialog: false,
    // {id, existing: [names], host, folder, count} (actions/uploadActions.jsx)
    uploadConflictDialogData: {existing: [], host: {}, folder: '', count: 0},

    displayPasteImageDialog: false,
    // {host, folder, name: the suggested file name} (actions/uploadActions.jsx pasteImage)
    pasteImageDialogData: {host: {}, folder: '', name: ''},
};

export default (state=initialState, action) => {
    switch(action.type) {

    case dialog.SHOW_NEW_COPY_JOB_DIALOG: {
        return {
            ...state,
            displayNewCopyJobDialog: true,
            newCopyJobDialogData: {
                ...state.newCopyJobDialogData,
                ...action.payload.data,
            }
        }
    }

    case dialog.HIDE_NEW_COPY_JOB_DIALOG: {
        return {
            ...state,
            displayNewCopyJobDialog: false,
            newCopyJobDialogData: initialState.newCopyJobDialogData,
        }
    }

    case dialog.SHOW_EDIT_COPY_JOB_DIALOG:
    case api.CREATE_COPY_JOB_SUCCESS:
    case api.RETRIEVE_COPY_JOB_SUCCESS:
    case api.STOP_COPY_JOB_SUCCESS:
    {
        const isUpdate = (
            action.type === api.RETRIEVE_COPY_JOB_SUCCESS ||
            action.type === api.STOP_COPY_JOB_SUCCESS
        );
        if (isUpdate && (
            !state.displayEditCopyJobDialog ||
            state.editCopyJobDialogData.id !== action.payload.id
        )) {
            // Response for a dialog that was closed or switched to another job in the meantime
            return state;
        }

        if (
            state.editCopyJobDialogData.progress_state === 'STOPPED' &&
            action.payload.progress_state === 'PROGRESS'
        ) {
            // TODO: This is a bit of a hack
            // Do not overwrite STOPPED due to race condition
            return state;
        }

        return {
            ...state,
            displayEditCopyJobDialog: true,
            editCopyJobDialogData: action.payload,
        }
    }

    case dialog.HIDE_EDIT_COPY_JOB_DIALOG:
    {
        return {
            ...state,
            displayEditCopyJobDialog: false,
            editCopyJobDialogData: initialState.editCopyJobDialogData,
        }
    }

    case dialog.SHOW_NEW_HASHSUM_JOB_DIALOG: {
        return {
            ...state,
            displayNewHashsumJobDialog: true,
            newHashsumJobDialogData: {
                ...state.newHashsumJobDialogData,
                ...action.payload.data,
            }
        }
    }

    case dialog.HIDE_NEW_HASHSUM_JOB_DIALOG: {
        return {
            ...state,
            displayNewHashsumJobDialog: false,
            newHashsumJobDialogData: initialState.newHashsumJobDialogData,
        }
    }

    case dialog.SHOW_EDIT_HASHSUM_JOB_DIALOG:
    case api.CREATE_HASHSUM_JOB_SUCCESS:
    case api.RETRIEVE_HASHSUM_JOB_SUCCESS:
    case api.STOP_HASHSUM_JOB_SUCCESS:
    {
        const isUpdate = (
            action.type === api.RETRIEVE_HASHSUM_JOB_SUCCESS ||
            action.type === api.STOP_HASHSUM_JOB_SUCCESS
        );
        if (isUpdate && (
            !state.displayEditHashsumJobDialog ||
            state.editHashsumJobDialogData.id !== action.payload.id
        )) {
            // Response for a dialog that was closed or switched to another job in the meantime
            return state;
        }

        return {
            ...state,
            displayEditHashsumJobDialog: true,
            editHashsumJobDialogData: action.payload,
        }
    }

    case dialog.HIDE_EDIT_HASHSUM_JOB_DIALOG: {
        return {
            ...state,
            displayEditHashsumJobDialog: false,
            editHashsumJobDialogData: initialState.editHashsumJobDialogData,
        }
    }

    case dialog.SHOW_NEW_CLOUD_CONNECTION_DIALOG: {
        return {
            ...state,
            displayNewCloudConnectionDialog: true,
        }
    }

    case dialog.HIDE_NEW_CLOUD_CONNECTION_DIALOG:
    case api.CREATE_CLOUD_CONNECTION_SUCCESS: {
        return {
            ...state,
            displayNewCloudConnectionDialog: initialState.displayNewCloudConnectionDialog,
            newCloudConnectionDialogData: initialState.newCloudConnectionDialogData
        }
    }

    case dialog.SHOW_EDIT_CLOUD_CONNECTION_DIALOG: {
        return {
            ...state,
            displayEditCloudConnectionDialog: true,
            editCloudConnectionDialogData: {
                ...action.payload,
            },
        }
    }

    case dialog.HIDE_EDIT_CLOUD_CONNECTION_DIALOG:
    case api.UPDATE_CLOUD_CONNECTION_SUCCESS:
    case api.DELETE_CLOUD_CONNECTION_SUCCESS: {
        return {
            ...state,
            displayEditCloudConnectionDialog: false,
            editCloudConnectionDialogData: initialState.editCloudConnectionDialogData,
        }
    }

    case upload.SHOW_UPLOAD_CONFLICT_DIALOG: {
        return {
            ...state,
            displayUploadConflictDialog: true,
            uploadConflictDialogData: action.payload.data,
        }
    }

    case upload.HIDE_UPLOAD_CONFLICT_DIALOG: {
        return {
            ...state,
            displayUploadConflictDialog: false,
            uploadConflictDialogData: initialState.uploadConflictDialogData,
        }
    }

    case upload.SHOW_PASTE_IMAGE_DIALOG: {
        return {
            ...state,
            displayPasteImageDialog: true,
            pasteImageDialogData: action.payload.data,
        }
    }

    case upload.HIDE_PASTE_IMAGE_DIALOG: {
        return {
            ...state,
            displayPasteImageDialog: false,
            pasteImageDialogData: initialState.pasteImageDialogData,
        }
    }

    case dialog.SHOW_MKDIR_DIALOG: {
        return {
            ...state,
            displayMkdirDialog: true,
            mkdirDialogData: {
                ...state.mkdirDialogData,
                ...action.payload.data,
            }
        }
    }

    case dialog.HIDE_MKDIR_DIALOG: {
        return {
            ...state,
            displayMkdirDialog: false,
            mkdirDialogData: initialState.mkdirDialogData,
        }
    }

    case dialog.SHOW_FILE_VIEWER_DIALOG: {
        return {
            ...state,
            displayFileViewerDialog: true,
            fileViewerDialogData: {...action.payload.data},
        }
    }

    case dialog.SET_FILE_VIEWER_MODE: {
        if (!state.displayFileViewerDialog) {
            return state;
        }
        return {
            ...state,
            fileViewerDialogData: {...state.fileViewerDialogData, mode: action.payload.mode, switched: true},
        }
    }

    case dialog.HIDE_FILE_VIEWER_DIALOG: {
        return {
            ...state,
            displayFileViewerDialog: false,
            fileViewerDialogData: initialState.fileViewerDialogData,
        }
    }

    case dialog.SHOW_SETTINGS_DIALOG: {
        return {
            ...state,
            displaySettingsDialog: true,
        }
    }

    case dialog.HIDE_SETTINGS_DIALOG: {
        return {
            ...state,
            displaySettingsDialog: false,
        }
    }

    case api.MAKE_DIRECTORY_REQUEST: {
        return {
            ...state,
            mkdirDialogData: {
                ...state.mkdirDialogData,
                loading: true,
            }
        }
    }
    case api.MAKE_DIRECTORY_SUCCESS:
    case api.MAKE_DIRECTORY_FAILURE:
    {
        return {
            ...state,
            mkdirDialogData: {
                ...state.mkdirDialogData,
                loading: false,
            }
        }
    }

    case auth.LOGOUT_REQUEST: {
        return initialState;
    }

    default:
        return state;
    }
};

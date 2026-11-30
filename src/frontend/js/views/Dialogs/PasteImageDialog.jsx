import React from 'react';
import { Modal, Button } from 'react-bootstrap'

import UriResource from 'components/UriResource.jsx'
import { uploadPathError } from 'utils/desktopDrop.js'

/**
 * Asks for the file name of an image pasted into the page (actions/uploadActions.jsx
 * pasteImage); the image goes to the folder of the focused pane.
 */
class PasteImageDialog extends React.Component {
    constructor(props) {
        super(props);
        this.inputRef = React.createRef();
        this.state = {name: props.data.name, error: null};
    }

    render() {
        const {host, folder} = this.props.data;
        return (
            <Modal show={true} onHide={() => this.props.onAnswer(null)}>
                <form action="#" onSubmit={event => this.handleSubmit(event)}>
                    <Modal.Header closeButton>
                        <Modal.Title>Save pasted image</Modal.Title>
                    </Modal.Header>
                    <Modal.Body className="paste-image-dialog">
                        <p>
                            Upload the image from the clipboard to{' '}
                            <UriResource protocol={host.type} path={folder} />.
                        </p>
                        <label className="form-label" htmlFor="paste-image-name"><b>File name</b></label>
                        <input
                            id="paste-image-name"
                            className="form-control"
                            type="text"
                            ref={this.inputRef}
                            value={this.state.name}
                            onChange={event => this.setState({name: event.target.value, error: null})}
                            required
                            autoComplete="off"
                        />
                        {this.state.error && <div className="text-danger mt-2">{this.state.error}</div>}
                    </Modal.Body>
                    <Modal.Footer>
                        <Button variant="secondary" onClick={() => this.props.onAnswer(null)}>
                            Cancel
                        </Button>
                        <Button variant="primary" type="submit">
                            Upload
                        </Button>
                    </Modal.Footer>
                </form>
            </Modal>
        );
    }

    handleSubmit(event) {
        event.preventDefault();
        const name = this.state.name.trim();
        const error = name.includes('/') ? 'The name cannot contain "/".' : uploadPathError(name);
        if (error) {
            this.setState({error});
            return;
        }
        this.props.onAnswer(name);
    }

    componentDidMount() {
        // Select the base name, so typing replaces "image1" but keeps ".png"
        const input = this.inputRef.current;
        const dot = this.state.name.lastIndexOf('.');
        input.focus();
        input.setSelectionRange(0, dot > 0 ? dot : this.state.name.length);
    }
}

PasteImageDialog.defaultProps = {
    data: {host: {}, folder: '', name: ''},
    onAnswer: (name) => {},
}

import {connect} from 'react-redux';
import {answerPasteImage} from 'actions/uploadActions.jsx'

const mapStateToProps = state => ({
    data: state.dialog.pasteImageDialogData,
});

const mapDispatchToProps = dispatch => ({
    onAnswer: name => dispatch(answerPasteImage(name)),
});

export default connect(mapStateToProps, mapDispatchToProps)(PasteImageDialog);

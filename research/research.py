#!/usr/bin/env python3
from __future__ import annotations

__copyright__ = 'Copyright (c) 2021-2026, Utrecht University'
__license__   = 'GPLv3, see LICENSE'

import os
import queue
import threading
from contextlib import suppress
from typing import Optional
from urllib.parse import parse_qs, urlparse

import magic
from flask import (
    Blueprint,
    g,
    jsonify,
    make_response,
    render_template,
    request,
    Response,
)
from flask import current_app as app
from irods import keywords as kw
from irods.exception import CAT_NO_ROWS_FOUND
from irods.manager.data_object_manager import DataObjectManager
from irods.message import iRODSMessage

import api
from cache_config import cache_view
from util import folder_template_path_check, get_parent_folders, log_error, unicode_secure_filename

research_bp = Blueprint('research_bp', __name__,
                        template_folder='templates',
                        static_folder='static/research',
                        static_url_path='/assets')


class Chunk:
    def __init__(self,
                 data_objects: Optional[DataObjectManager],
                 path: Optional[str],
                 number: int,
                 size: int,
                 data: Optional[str],
                 resource: Optional[str],
                 register_checksum: bool = False) -> None:
        self.data_objects: Optional[DataObjectManager] = data_objects
        self.path: Optional[str] = path
        self.number: int = number
        self.size: int = size
        self.data: Optional[str] = data
        self.resource: Optional[str] = resource
        self.register_checksum: bool = register_checksum


q: queue.Queue[Chunk] = queue.Queue(4)
r: queue.Queue[bool] = queue.Queue(1)


def irods_writer() -> None:
    failure = False
    while True:
        chunk = q.get()
        if chunk.path and chunk.data_objects is not None:
            if not failure:
                try:
                    # Ask iRODS to register a checksum when this chunk is closed. iRODS then
                    # hashes the whole replica in the same request, so the uploaded object has a
                    # checksum straight away. A rename of a .part object keeps that checksum.
                    options = {kw.REG_CHKSUM_KW: ''} if chunk.register_checksum else {}
                    with chunk.data_objects.open(chunk.path, 'a', chunk.resource, **options) as obj_desc:
                        obj_desc.seek(int(chunk.size * (chunk.number - 1)))
                        obj_desc.write(chunk.data)
                except Exception:
                    failure = True
                    log_error(f"Chunk upload failed for {chunk.path}")
                finally:
                    with suppress(Exception):
                        obj_desc.close()
            else:
                # Report back about failures.
                r.put(failure)
                failure = False
        q.task_done()


threading.Thread(target=irods_writer, name='irods-writer', daemon=True).start()


@research_bp.route('/')
@research_bp.route('/browse')
@cache_view()
def index() -> Response:
    return render_template('research/browse.html')


def build_object_path(path: str, relative_path: str, filename: str) -> str:
    relative_path = os.path.dirname(relative_path)
    path = path.lstrip("/")

    # Build relative path.
    if relative_path:
        base_dir = os.path.join("/" + g.irods.zone, 'home', path, relative_path)
        # Ensure upload collection exists.
        if not g.irods.collections.exists(base_dir):
            g.irods.collections.create(base_dir)
    else:
        base_dir = os.path.join("/" + g.irods.zone, 'home', path)

    return os.path.join(base_dir, filename)


def _file_is_text(text_string: str) -> bool:
    file_type = magic.from_buffer(text_string)
    return 'text' in file_type


@research_bp.route('/upload_folder_template', methods=['POST'])
def upload_folder_template() -> Response:
    file = request.files['file']

    # Check that file is text file
    try:
        file_content_pre = file.read().decode('utf-8')
    except Exception:
        response = make_response({'errors': ["File is not text file."]}, 400)
        response.headers["Content-Type"] = "application/json"
        return response

    # Limit file size to 1 MiB to prevent abuse or accidental DOS
    if len(file_content_pre) > 1048576:
        response = make_response({'errors': ["File exceeds the 1 MiB limit."]}, 400)
        response.headers["Content-Type"] = "application/json"
        return response

    # Check that file has valid content
    if not _file_is_text(file_content_pre[:2000]):
        response = make_response({'errors': ["File is empty."]}, 400)
        response.headers["Content-Type"] = "application/json"
        return response

    file_content = file_content_pre.split('\n')
    if not file_content:
        response = make_response({'errors': ["Could not read file content."]}, 500)
        response.headers["Content-Type"] = "application/json"
        return response

    # Parse current folder
    base_url = request.referrer
    parsed_url = urlparse(base_url)
    current_folder = parse_qs(parsed_url.query)['dir'][0]

    # Process template file
    folders = set()
    errors = []

    for i, line in enumerate(file_content):
        line = line.rstrip()
        if line != '' and not line.isspace():  # Skip lines that are empty or whitespaces
            if '\\' in line:  # If path contains backslash, replace with slash
                line = line.replace('\\', '/')
            if line.endswith('/'):  # If path ends with slash, remove it
                line = line.rstrip('/')

            error = folder_template_path_check(i, line)
            if error:
                errors.append(error)
            else:
                # Add all parent folders (and this folder) found in path
                folders.update(get_parent_folders(line))

    if len(folders) == 0:  # If no paths are in the list, no valid paths were found in file
        errors.append("No valid paths were found in file.")

    if len(errors) > 0:  # Do not process if there are errors
        log_error(
            "Error(s) occurred while processing the template file."
        )
        response = make_response({'errors': errors}, 400)
        response.headers["Content-Type"] = "application/json"
        return response

    # Sort folders before creating them
    folders_list = sorted(folders)

    # Create all folders
    base_path = f"/{g.irods.zone}/home"
    responses = []
    for folder in folders_list:
        parent = str(folder.parents[0])
        if parent == '/':  # If path has parents, append parents to collection
            coll = base_path + current_folder
        else:
            coll = base_path + current_folder + parent

        response = api.call('research_folder_add', data={'coll': coll, 'new_folder_name': folder.name})
        portal_response = {
            "folder": str(folder),
            "status": response['status'],
            "status_info": response['status_info']
        }
        responses.append(portal_response)

    response = make_response({"responses": responses}, 200)
    response.headers["Content-Type"] = "application/json"
    return response


@research_bp.route('/upload', methods=['GET'])
def upload_get() -> Response:
    flow_identifier = request.args.get('flowIdentifier', type=str)
    flow_chunk_number = request.args.get('flowChunkNumber', type=int)
    flow_total_chunks = request.args.get('flowTotalChunks', type=int)
    flow_chunk_size = request.args.get('flowChunkSize', type=int)
    flow_relative_path = request.args.get('flowRelativePath', type=str)

    flow_filename = request.args.get('flowFilename', type=str)
    flow_filename = unicode_secure_filename(flow_filename)

    filepath = request.args.get('filepath', type=str)

    if (not flow_identifier or not flow_filename or not flow_chunk_number
       or not flow_total_chunks or not flow_chunk_size or not filepath):
        # Parameters are missing or invalid.
        response = make_response(jsonify({"message": "Parameter missing or invalid"}), 500)
        response.headers["Content-Type"] = "application/json"
        return response

    object_path = build_object_path(filepath, flow_relative_path, flow_filename)

    # Partial file name for chunked uploads.
    if flow_total_chunks > 1 and app.config.get('UPLOAD_PART_FILES'):
        object_path = f"{object_path}.part"

    if flow_total_chunks == 1:
        # Ensuring single chunk files get to the overwrite stage as well
        response = make_response(jsonify({"message": "Chunk not found"}), 204)
        response.headers["Content-Type"] = "application/json"
        return response

    try:
        obj = g.irods.data_objects.get(object_path)

        if obj.replicas[0].size > int(flow_chunk_size * (flow_chunk_number - 1)):
            # Chunk already exists.
            response = make_response(jsonify({"message": "Chunk found"}), 200)
            response.headers["Content-Type"] = "application/json"
            return response
        else:
            raise Exception
    except Exception:
        # Chunk does not exist and needs to be uploaded.
        response = make_response(jsonify({"message": "Chunk not found"}), 204)
        response.headers["Content-Type"] = "application/json"
        return response


@research_bp.route('/upload', methods=['POST'])
def upload_post() -> Response:
    flow_identifier = request.form.get('flowIdentifier', type=str)
    flow_chunk_number = request.form.get('flowChunkNumber', type=int)
    flow_total_chunks = request.form.get('flowTotalChunks', type=int)
    flow_chunk_size = request.form.get('flowChunkSize', type=int)
    flow_relative_path = request.form.get('flowRelativePath', type=str)

    flow_filename = request.form.get('flowFilename', type=str)
    flow_filename = unicode_secure_filename(flow_filename)

    filepath = request.form.get('filepath', type=str)

    if (not flow_identifier or not flow_filename or not flow_chunk_number
       or not flow_total_chunks or not flow_chunk_size or not filepath):
        # Parameters are missing or invalid.
        response = make_response(jsonify({"message": "Parameter missing or invalid"}), 500)
        response.headers["Content-Type"] = "application/json"
        return response

    object_path = build_object_path(filepath, flow_relative_path, flow_filename)

    # Partial file name for chunked uploads.
    if flow_total_chunks > 1 and app.config.get('UPLOAD_PART_FILES'):
        object_path = f"{object_path}.part"

    # Get the chunk data.
    chunk_data = request.files['file']
    encode_unicode_content = iRODSMessage.encode_unicode(chunk_data.stream.read())

    # Truncate the existing data object, if present. This ensures that overwriting an
    # existing data object with a smaller file works as expected.
    if flow_chunk_number == 1:
        try:
            g.irods.data_objects.truncate(object_path, 0)
        except CAT_NO_ROWS_FOUND:
            # No file was present, which is okay.
            pass
        except Exception as e:
            log_error(f"Error occurred when truncating existing object on upload at {object_path} ({str(type(e))}:{str(e)})")
            response = make_response(jsonify({"message": "Upload failed when truncating existing data object."}), 500)
            response.headers["Content-Type"] = "application/json"
            return response

    # Write chunk data.
    q.put(Chunk(
        g.irods.data_objects,
        object_path,
        flow_chunk_number,
        flow_chunk_size,
        encode_unicode_content,
        app.config.get('IRODS_DEFAULT_RESC'),
        # Have iRODS compute the checksum when the last chunk is closed, unless disabled
        # (then the ruleset computes it afterwards).
        register_checksum=(flow_chunk_number == flow_total_chunks
                           and app.config.get('UPLOAD_CHECKSUM_ON_CLOSE', True))
    ))

    # check at the end, and after every Gb
    if flow_total_chunks == flow_chunk_number:
        need_to_check_flow = True
    else:
        flow_check_byte_interval = 2**30  # Check upload flow (at least) every 1 GB
        flow_check_chunk_interval = int(flow_check_byte_interval / min(flow_chunk_size, flow_check_byte_interval))
        need_to_check_flow = flow_chunk_number % flow_check_chunk_interval == 0

    if need_to_check_flow:
        q.put(Chunk(None, None, 0, 0, None, None))
        q.join()

    if not r.empty():
        # Failure in upload writer thread.
        r.get()
        response = make_response(jsonify({"message": "Chunk upload failed"}), 500)
        response.headers["Content-Type"] = "application/json"
        return response

    # Rename partial file name when complete for chunked uploads.
    if app.config.get('UPLOAD_PART_FILES') and flow_total_chunks > 1 and flow_total_chunks == flow_chunk_number:
        final_object_path = build_object_path(filepath, flow_relative_path, flow_filename)
        try:
            # overwriting doesn't work using the move command, therefore unlink the previous file first
            g.irods.data_objects.unlink(final_object_path, force=True)
        except CAT_NO_ROWS_FOUND:
            # No file was present, which is okay.
            pass
        except Exception as e:
            log_error(
                f"Error occurred on upload when unlinking existing object at {final_object_path} ({str(type(e))}:{str(e)})"
            )
            response = make_response(jsonify({"message": "Upload failed when removing existing data object."}), 500)
            response.headers["Content-Type"] = "application/json"
            return response

        g.irods.data_objects.move(object_path, final_object_path)

    response = make_response(jsonify({"message": "Chunk upload succeeded"}), 200)
    response.headers["Content-Type"] = "application/json"
    return response


@research_bp.route('/metadata/form')
def form() -> Response:
    path = request.args.get('path')
    return render_template('research/metadata-form.html', path=path)

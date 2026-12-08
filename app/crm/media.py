"""Files attached to outgoing messages: what WhatsApp accepts, storing an upload, its public address."""
import re
import secrets

from app import config
from app.models import MediaFile

MAX_BYTES = 16 * 1024 * 1024          # WhatsApp's limit for any media sent through Twilio
# extension -> content type, for everything WhatsApp delivers (images, audio, video, documents, contacts)
TYPES = {
    "jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png",
    "mp3": "audio/mpeg", "ogg": "audio/ogg", "amr": "audio/amr", "aac": "audio/aac", "m4a": "audio/mp4",
    "mp4": "video/mp4", "3gp": "video/3gpp",
    "pdf": "application/pdf", "txt": "text/plain", "csv": "text/csv", "vcf": "text/vcard",
    "doc": "application/msword",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xls": "application/vnd.ms-excel",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "ppt": "application/vnd.ms-powerpoint",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}
ACCEPT = ",".join("." + ext for ext in TYPES)       # for <input type="file" accept>


class BadFile(ValueError):
    """The upload can't be sent (wrong kind of file, too big, empty)."""


def kind(content_type):
    """image | audio | video | document"""
    top = (content_type or "").split("/")[0]
    return top if top in ("image", "audio", "video") else "document"


def safe_name(name):
    name = re.sub(r"[^\w.\- ]+", "_", (name or "").replace("\\", "/").split("/")[-1]).strip(" .")
    return name[:120] or "file"


def store(session, upload, user=None):
    """Keep an uploaded file (a werkzeug FileStorage) for sending. Raises BadFile. No commit."""
    name = safe_name(getattr(upload, "filename", ""))
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if ext not in TYPES:
        raise BadFile(f"WhatsApp can't deliver a .{ext or '?'} file. Send a picture (JPG, PNG), a PDF or Office "
                      "document, an MP4 video or an MP3 / OGG audio file.")
    data = upload.read(MAX_BYTES + 1)
    if not data:
        raise BadFile("That file is empty.")
    if len(data) > MAX_BYTES:
        raise BadFile("That file is larger than 16 MB, the most WhatsApp accepts.")
    f = MediaFile(token=secrets.token_urlsafe(24), filename=name, content_type=TYPES[ext], size=len(data),
                  data=data, user_id=user.id if user is not None else None)
    session.add(f)
    session.flush()
    return f


def path(f):
    return f"/t/m/{f.token}/{f.filename}"


def public_url(f):
    """Where Twilio fetches the file. The token is the only protection, like the tracking links."""
    from urllib.parse import quote
    return config.TRACK_BASE_URL + quote(path(f))


def describe(f):
    """What a message remembers about its attachment (kept in the message's `meta`)."""
    return {"id": f.id, "token": f.token, "name": f.filename, "type": f.content_type, "size": f.size}

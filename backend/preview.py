"""File types and single byte ranges supported by the authenticated viewer."""
import re

TYPES = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".webp": "image/webp", ".gif": "image/gif", ".avif": "image/avif",
    ".pdf": "application/pdf", ".mp4": "video/mp4", ".m4v": "video/mp4",
    ".mov": "video/quicktime", ".webm": "video/webm", ".ogv": "video/ogg",
}

def matches(media_type, header):
    if media_type == "image/png":
        return header.startswith(b"\x89PNG\r\n\x1a\n")
    if media_type == "image/jpeg":
        return header.startswith(b"\xff\xd8\xff")
    if media_type == "image/gif":
        return header.startswith((b"GIF87a", b"GIF89a"))
    if media_type == "image/webp":
        return header[:4] == b"RIFF" and header[8:12] == b"WEBP"
    if media_type == "image/avif":
        return header[4:12] in (b"ftypavif", b"ftypavis")
    if media_type == "application/pdf":
        return header.startswith(b"%PDF-")
    if media_type == "video/webm":
        return header.startswith(b"\x1a\x45\xdf\xa3")
    if media_type == "video/ogg":
        return header.startswith(b"OggS")
    return header[4:8] == b"ftyp"

def byte_range(header, length):
    if header is None:
        return 0, length
    match = re.fullmatch(r"bytes=([0-9]{0,12})-([0-9]{0,12})",header)
    if not match or length == 0:
        raise ValueError("Unsupported byte range")
    first, last = match.groups()
    if not first:
        if not last or int(last) == 0:
            raise ValueError("Invalid suffix")
        return max(0,length-int(last)), length
    start = int(first)
    end = min(length,int(last)+1) if last else length
    if start >= end:
        raise ValueError("Unsatisfiable range")
    return start,end

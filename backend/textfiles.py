"""Classify bounded, inert text previews without executing file contents."""
import codecs
from pathlib import Path

PAGE = 32 * 1024
SAMPLE = 8192
TEXT_SUFFIXES = frozenset("""
.txt .md .markdown .log .rtf .py .js .ts .jsx .tsx .html .htm .css .c .h .cpp
.cxx .cc .hpp .cs .java .kt .kts .swift .rs .go .php .lua .sql .sh .bash .zsh
.ps1 .bat .cmd .json .jsonl .xml .yaml .yml .toml .ini .cfg .conf .csv .tsv
.gitignore .gitattributes .gitmodules .gitconfig .dockerignore
""".split())
TEXT_NAMES = frozenset(("readme","license","copying","notice","dockerfile","makefile",".gitignore",
                       ".gitattributes",".gitmodules",".gitconfig",".dockerignore"))
PRIVATE_NAMES = frozenset((".npmrc",".pypirc",".netrc",".pgpass","credentials","credentials.json",
                           "secrets.json","secrets.yaml","secrets.yml","id_rsa","id_ed25519"))

def sensitive(name):
    name = name.casefold()
    return name in PRIVATE_NAMES or name in {"env",".env"} or name.startswith((".env.","env.")) or (
        Path(name).suffix in {".env",".pem",".key",".p12",".pfx",".kdbx"})

def eligible(name):
    name = name.casefold()
    suffix = Path(name).suffix
    return not sensitive(name) and (name in TEXT_NAMES or suffix in TEXT_SUFFIXES or (
        not suffix and not name.startswith(".")))

def detect_encoding(data, complete):
    for marker, encoding in ((codecs.BOM_UTF8,"utf-8"),(codecs.BOM_UTF16_LE,"utf-16-le"),
                             (codecs.BOM_UTF16_BE,"utf-16-be")):
        if data.startswith(marker):
            break
    else:
        marker,encoding = b"","utf-8"
    text, _ = decode(data[len(marker):],encoding,complete)
    if data and not text and complete and len(data)>len(marker):
        raise ValueError("Unsupported encoding")
    return encoding,len(marker)

def decode(data, encoding, complete):
    decoder = codecs.getincrementaldecoder(encoding)(errors="strict")
    text = decoder.decode(data,final=complete)
    if any((ord(char)<32 and char not in "\t\n\r\f") or ord(char)==127 for char in text):
        raise ValueError("Binary control character")
    pending = decoder.getstate()[0]
    return text,len(data)-len(pending)

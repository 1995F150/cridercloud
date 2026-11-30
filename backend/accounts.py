"""Single-use invitation and cookie-session primitives."""
import hashlib,hmac,os,re,secrets
from time import time

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS accounts(username TEXT PRIMARY KEY, salt BLOB NOT NULL,
       password_hash BLOB NOT NULL, created INTEGER NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS sessions(token_hash TEXT PRIMARY KEY, username TEXT NOT NULL,
       expires INTEGER NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS invites(id TEXT PRIMARY KEY, token_hash TEXT UNIQUE NOT NULL,
       expires INTEGER NOT NULL, used_by TEXT, revoked INTEGER NOT NULL DEFAULT 0)""",
)
SESSION_AGE=14*86400
INVITE_AGE=2*86400

def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()

def username(value):
    value=value.strip().lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{2,31}",value):
        raise ValueError("Username must be 3–32 letters, numbers, dots, dashes, or underscores")
    return value

def password_hash(password,salt):
    return hashlib.scrypt(password.encode(),salt=salt,n=2**15,r=8,p=1,dklen=32,maxmem=64*1024**2)

def fresh_password(password):
    if not 12<=len(password)<=128:
        raise ValueError("Password must be 12–128 characters")
    salt=os.urandom(16)
    return salt,password_hash(password,salt)

def verify(row,password):
    if len(password)>128:
        return False
    salt=row["salt"] if row else b"CriderCloudDummy!"
    result=password_hash(password,salt)
    return bool(row and hmac.compare_digest(row["password_hash"],result))

def session(db,user):
    token=secrets.token_urlsafe(32)
    cutoff=int(time())
    db.execute("DELETE FROM sessions WHERE expires<=?",(cutoff,))
    db.execute("INSERT INTO sessions VALUES(?,?,?)",(digest(token),user,cutoff+SESSION_AGE))
    return token

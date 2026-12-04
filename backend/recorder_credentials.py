"""Local, private session exchange between the desk and recorder."""
import hashlib
import json
import os
from datetime import datetime, time, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile

from backend.market_calendar import IST


def write_private(path, content):
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False, mode='w', encoding='utf-8') as stream:
        temporary = Path(stream.name)
        try:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def publish_session(path, adapter, now):
    token = adapter.access_token
    if not token:
        raise ValueError('Kite session is unavailable')
    now = now.astimezone(IST)
    expires = datetime.combine(now.date() + timedelta(days=1), time(6), IST)
    key_id = hashlib.sha256(adapter.settings.key.encode()).hexdigest()
    write_private(path, json.dumps(dict(key_id=key_id, token=token, issued_at=now.isoformat(),
                                        expires_at=expires.isoformat())))


def read_session(path, key, now):
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8'))
        if (data['key_id'] == hashlib.sha256(key.encode()).hexdigest()
                and datetime.fromisoformat(data['issued_at']) <= now < datetime.fromisoformat(data['expires_at'])
                and isinstance(data['token'], str) and data['token']):
            return data
    except (OSError, TypeError, ValueError, KeyError):
        pass
    return None

"""Read historical feed tables across the archive cutover."""
from datetime import date
import json
from urllib.error import URLError
from urllib.request import urlopen

import sqlalchemy as sa

from backend.feed_recorder import FeedRecorder


class ArchiveFeeds:
    def __init__(self, market, original, archive, cutover, status_url=None):
        self.db, self.cutover = original, cutover
        self.original = FeedRecorder(market, original)
        self.archive = FeedRecorder(market, archive)
        self.status_url = status_url

    def bind_for(self, session):
        return self.reader_for(session).db

    def reader_for(self, session):
        if isinstance(session, str):
            session = date.fromisoformat(session)
        return self.archive if session >= self.cutover else self.original

    def start(self):
        pass

    def stop(self):
        pass

    def sessions(self, limit=60):
        legacy = [r for r in self.original.sessions(limit) if date.fromisoformat(r['session_date']) < self.cutover]
        try:
            archived = [r for r in self.archive.sessions(limit) if date.fromisoformat(r['session_date']) >= self.cutover]
        except sa.exc.SQLAlchemyError:
            archived = []
        return (archived + legacy)[:limit]

    def query(self, session, *args, **kwargs):
        return self.reader_for(session).query(session, *args, **kwargs)

    def query_ticks(self, session, *args, **kwargs):
        return self.reader_for(session).query_ticks(session, *args, **kwargs)

    def status(self):
        base = self.archive.status()
        base.update(external=True, archive_cutover=str(self.cutover))
        if self.status_url:
            try:
                with urlopen(self.status_url, timeout=.5) as reply:
                    ticks = json.load(reply)
                base['tick_archive'] = ticks
                base['enabled'] = ticks['enabled']
                base.update(ticks.get('minute_bars', {}))
            except (URLError, OSError, ValueError, KeyError):
                base['error_code'] = 'RECORDER_UNREACHABLE'
                base['tick_archive']['error_code'] = 'RECORDER_UNREACHABLE'
        return base

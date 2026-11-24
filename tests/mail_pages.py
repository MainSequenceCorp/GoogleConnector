"""Drain bounded enrollment pages in import-service tests."""

from src.mail_schedule import BatchRequest


def extract_due(read, through):
    deferred, again = 0, True
    while again:
        cursor, again = None, False
        while True:
            page = read(BatchRequest(through=through, after=cursor))
            deferred += page.deferred
            again |= page.again
            cursor = page.cursor
            if cursor is None:
                break
    return deferred

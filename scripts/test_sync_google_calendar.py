import io
import unittest
from contextlib import redirect_stderr
from unittest.mock import MagicMock

from googleapiclient.errors import HttpError
from httplib2 import Response

from sync_google_calendar import sync_events


def http_error(status):
    return HttpError(Response({"status": str(status)}), b"{}")


class SyncConflictTests(unittest.TestCase):
    def setUp(self):
        self.service = MagicMock()
        self.events = self.service.events.return_value
        self.events.list.return_value.execute.return_value = {"items": []}
        self.event = {
            "id": "event123",
            "extendedProperties": {"private": {"sourceUid": "source-uid"}},
        }

    def test_conflict_logs_existing_event_state_and_reraises(self):
        error = http_error(409)
        self.events.insert.return_value.execute.side_effect = error
        self.events.get.return_value.execute.return_value = {
            "status": "confirmed",
            "extendedProperties": {
                "private": {"giantsCalendarSync": "true", "sourceUid": "source-uid"}
            },
        }
        output = io.StringIO()
        with redirect_stderr(output), self.assertRaises(HttpError) as raised:
            sync_events(self.service, "calendar", [self.event])
        self.assertIs(raised.exception, error)
        self.assertIn("event_id=event123, source_uid=source-uid", output.getvalue())
        self.assertIn("status=confirmed, sync_marker=true, source_uid_matches=True", output.getvalue())
        self.events.get.assert_called_once_with(calendarId="calendar", eventId="event123")
        self.events.update.assert_not_called()
        self.events.delete.assert_not_called()

    def test_conflict_logs_missing_metadata(self):
        self.events.insert.return_value.execute.side_effect = http_error(409)
        self.events.get.return_value.execute.return_value = {"status": "cancelled"}
        output = io.StringIO()
        with redirect_stderr(output), self.assertRaises(HttpError):
            sync_events(self.service, "calendar", [self.event])
        self.assertIn(
            "status=cancelled, sync_marker=<missing>, source_uid_matches=<missing>",
            output.getvalue(),
        )

    def test_conflict_lookup_failure_preserves_original_error(self):
        error = http_error(409)
        self.events.insert.return_value.execute.side_effect = error
        self.events.get.return_value.execute.side_effect = http_error(410)
        output = io.StringIO()
        with redirect_stderr(output), self.assertRaises(HttpError) as raised:
            sync_events(self.service, "calendar", [self.event])
        self.assertIs(raised.exception, error)
        self.assertIn("conflict lookup failed: HTTP 410", output.getvalue())

    def test_other_insert_errors_do_not_trigger_lookup(self):
        self.events.insert.return_value.execute.side_effect = http_error(403)
        with self.assertRaises(HttpError):
            sync_events(self.service, "calendar", [self.event])
        self.events.get.assert_not_called()

    def test_successful_insert_does_not_trigger_lookup(self):
        self.assertEqual(sync_events(self.service, "calendar", [self.event]), (1, 0, 0))
        self.events.get.assert_not_called()


if __name__ == "__main__":
    unittest.main()

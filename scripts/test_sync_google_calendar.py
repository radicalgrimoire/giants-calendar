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
            "status": "confirmed",
            "extendedProperties": {"private": {"sourceUid": "source-uid"}},
        }

    def test_restores_matching_deleted_event_using_etag(self):
        self.events.insert.return_value.execute.side_effect = http_error(409)
        self.events.get.return_value.execute.return_value = {
            "status": "cancelled",
            "etag": '"version"',
            "extendedProperties": {
                "private": {"giantsCalendarSync": "true", "sourceUid": "source-uid"}
            },
        }
        request = self.events.update.return_value
        request.headers = {}
        request.execute.return_value = {"status": "confirmed"}
        with redirect_stderr(io.StringIO()):
            result = sync_events(self.service, "calendar", [self.event])
        self.assertEqual(result, (0, 1, 0))
        self.events.update.assert_called_once_with(
            calendarId="calendar", eventId="event123", body=self.event
        )
        self.assertEqual(request.headers["If-Match"], '"version"')
        self.events.delete.assert_not_called()

    def test_does_not_restore_unverified_or_cancelled_events(self):
        for marker, uid, etag, desired_status in (
            ("false", "source-uid", '"version"', "confirmed"),
            ("true", "other-uid", '"version"', "confirmed"),
            ("true", "source-uid", None, "confirmed"),
            ("true", "source-uid", '"version"', "cancelled"),
        ):
            with self.subTest(marker=marker, uid=uid, etag=etag, status=desired_status):
                self.events.update.reset_mock()
                self.events.insert.return_value.execute.side_effect = http_error(409)
                self.events.get.return_value.execute.return_value = {
                    "status": "cancelled",
                    "etag": etag,
                    "extendedProperties": {
                        "private": {"giantsCalendarSync": marker, "sourceUid": uid}
                    },
                }
                self.event["status"] = desired_status
                with redirect_stderr(io.StringIO()), self.assertRaises(HttpError):
                    sync_events(self.service, "calendar", [self.event])
                self.events.update.assert_not_called()

    def test_restore_failure_is_not_reported_as_success(self):
        self.events.insert.return_value.execute.side_effect = http_error(409)
        self.events.get.return_value.execute.return_value = {
            "status": "cancelled",
            "etag": '"version"',
            "extendedProperties": {
                "private": {"giantsCalendarSync": "true", "sourceUid": "source-uid"}
            },
        }
        self.events.update.return_value.execute.return_value = {"status": "cancelled"}
        with redirect_stderr(io.StringIO()), self.assertRaisesRegex(RuntimeError, "not restored"):
            sync_events(self.service, "calendar", [self.event])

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

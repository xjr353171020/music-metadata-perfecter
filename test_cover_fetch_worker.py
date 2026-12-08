import unittest
from unittest.mock import Mock, patch

from cover_fetch_worker import CoverFetchWorker


class CoverFetchWorkerTests(unittest.TestCase):
    def test_downloads_best_artwork_in_first_satisfactory_response(self):
        search = Mock(status_code=200)
        search.json.return_value = {
            "resultCount": 2,
            "results": [
                {"collectionName": "Discovery", "artistName": "Other",
                 "artworkUrl100": "https://example.test/other/100x100bb.jpg"},
                {"collectionName": "Discovery", "artistName": "Daft Punk",
                 "artworkUrl100": "https://example.test/exact/100x100bb.jpg"},
            ],
        }
        worker = CoverFetchWorker("Daft Punk", "Discovery", "")
        finished = Mock()
        worker.finished_sig.connect(finished)
        with patch("cover_fetch_worker.requests.Session.get",
                   side_effect=[search, Mock(status_code=200, content=b"cover")]) as get:
            worker.run()

        self.assertEqual(get.call_count, 2)
        self.assertEqual(get.call_args.args[0], "https://example.test/exact/10000x10000bb.jpg")
        finished.assert_called_once()
        results, stats, _, _, cancelled = finished.call_args.args
        self.assertFalse(cancelled)
        self.assertEqual(results[0]["data"], b"cover")
        self.assertIn("1.00", stats["am"])

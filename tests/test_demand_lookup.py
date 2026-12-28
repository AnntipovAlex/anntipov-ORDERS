import unittest
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

from app import AppError, BASE, MoySklad, Panel, linked


class DemandLookupTests(unittest.TestCase):
    def setUp(self):
        self.client = MoySklad()
        self.ids = [str(UUID(int=n)) for n in range(1, 5)]
        self.agent = BASE + "entity/counterparty/" + str(UUID(int=20))
        self.dates = dict(zip(self.ids, ("2026-12-27 21:03:00.500", "2026-12-28 09:00:00",
                                         "2026-12-24 13:15:00", None)))
        self.queries = []
        self.demands = []
        self.client.request = self.request

    def request(self, path):
        url = urlsplit(path)
        if url.path.startswith("entity/customerorder/"):
            oid = url.path.split("/")[-1]
            return {"id": oid, "name": "Заказ", "created": self.dates[oid], "shippedSum": 0,
                    "deliveryPlannedMoment": "2026-12-29 12:00:00",
                    "agent": {"meta": {"href": self.agent}}}
        self.assertEqual(url.path, "entity/demand")
        query = parse_qs(url.query)
        self.queries.append(query)
        offset, limit = int(query["offset"][0]), int(query["limit"][0])
        return {"rows": self.demands[offset:offset + limit], "meta": {"size": len(self.demands)}}

    def draft(self, oid):
        return {"customerOrder": {"meta": {"href": BASE + "entity/customerorder/" + oid}},
                "applicable": False, "moment": "2020-01-01 00:00:00", "updated": "2026-12-28 09:01:00"}

    def test_check_updates_including_backdated_drafts_and_later_pages(self):
        self.demands = [self.draft(self.ids[1])] * 500 + [self.draft(self.ids[0])]
        self.assertTrue(linked(self.client.order(self.ids[0])))
        self.assertEqual([q["offset"] for q in self.queries], [["0"], ["500"]])
        for query in self.queries:
            self.assertEqual(query["filter"], ["agent=" + self.agent + ";updated>=2026-12-27 00:00:00"])

    def test_extend_coverage_for_older_orders_and_fallback_for_missing_date(self):
        cache = {}
        self.assertFalse(linked(self.client.order(self.ids[0], cache)))
        self.assertFalse(linked(self.client.order(self.ids[1], cache)))
        self.assertEqual(len(self.queries), 1)
        self.demands = [self.draft(self.ids[2])]
        self.assertTrue(linked(self.client.order(self.ids[2], cache)))
        self.assertEqual(self.queries[1]["filter"], [
            "agent=" + self.agent + ";updated>=2026-12-24 00:00:00;updated<2026-12-27 00:00:00"])
        self.demands = [self.draft(self.ids[3])]
        self.assertTrue(linked(self.client.order(self.ids[3], cache)))
        self.assertEqual(self.queries[2]["filter"], ["agent=" + self.agent + ";updated<2026-12-24 00:00:00"])
        self.assertTrue(linked(self.client.order(self.ids[2], cache)))
        self.assertEqual(len(self.queries), 3)

    def test_invalid_date_uses_full_history(self):
        self.dates[self.ids[0]] = "2026-02-31 00:00:00"
        self.demands = [self.draft(self.ids[0])]
        self.assertTrue(linked(self.client.order(self.ids[0])))
        self.assertEqual(self.queries[0]["filter"], ["agent=" + self.agent])

    def test_direct_evidence_always_blocks_and_skips_history(self):
        for evidence in ({"demands": [self.draft(self.ids[0])]},
                         {"demands": {"rows": [], "meta": {"size": 1}}},
                         {"demands": [], "shippedSum": 100}, {"shippedSum": 100}):
            self.client.request = lambda path: dict(evidence)
            self.client.rows = lambda path: self.fail("unexpected list request")
            self.assertTrue(linked(self.client.order(self.ids[0])))

    def test_incomplete_response_does_not_cache_absence(self):
        cache = {}
        self.client.request = lambda path: ({"meta": {"size": 5}, "rows": []}
                                            if path.startswith("entity/demand?") else self.request(path))
        with self.assertRaisesRegex(AppError, "неполную выборку"):
            self.client.order(self.ids[0], cache)
        self.assertEqual(cache, {})

    def test_write_rechecks_links_even_when_preview_had_no_demand(self):
        panel = Panel(self.client, ":memory:", allow_writes=True)
        self.addCleanup(panel.db.close)
        self.client.positions = lambda oid: [{"quantity": 1, "assortment": {"meta": {"type": "service"}}}]
        self.client.create = lambda *args: self.fail("duplicate creation")
        preview = panel.preview({"ids": self.ids[:1], "moment": "2026-12-29T12:00"})
        self.assertNotIn("error", preview["rows"][0])
        self.demands = [self.draft(self.ids[0])]
        result = panel.execute({"preview": preview["preview"], "confirm": True})
        self.assertEqual(result["report"][0]["error"], "Отгрузка уже существует")
        self.assertEqual(len(self.queries), 2)

import unittest
from decimal import Decimal
from app import AppError, Demo, Panel, linked, moment_value, planned_match, stock_decision


class PanelTests(unittest.TestCase):
    def setUp(self):
        self.client = Demo()
        self.panel = Panel(self.client, ":memory:")
        self.addCleanup(self.panel.db.close)
        self.ids = list(self.client.data)[:3]
        self.moment = "2026-12-29T14:30"

    def test_search_and_planned(self):
        x = self.panel.search({"agent": "agent-1", "state": "state-1",
                               "planned": "2026-12-29T12:00"})
        self.assertEqual(x["total"], 3)
        self.assertEqual(len(x["missing"]), 2)
        self.assertEqual(self.panel.search({"planned": "2026-12-30T12:00"})["total"], 0)
        self.assertEqual(self.panel.search({"planned": "2026-12-29"})["total"], 4)
        self.assertEqual(self.panel.search({"planned": "2026-12-30"})["total"], 0)
        with self.assertRaises(AppError):
            self.panel.search({"planned": "2026-02-31"})

    def test_exclude_agent_substring(self):
        all_orders = self.panel.search({})
        filtered = self.panel.search({"excludeAgent": "  ИНТЕРНЕТ-МАГАЗИН  "})
        partial = self.panel.search({"excludeAgent": "магазин"})
        self.assertEqual(all_orders["total"], 4)
        self.assertEqual(filtered["total"], 3)
        self.assertEqual(partial["total"], 3)
        included = self.panel.search({"agentContains": "МАГАЗИН"})
        self.assertEqual(included["total"], 1)
        self.assertEqual(included["missing"][0]["name"], "Заказ 4")
        self.assertNotIn("Заказ 4", [o["name"] for o in filtered["missing"]])

    def test_production_status(self):
        states = self.client.options("")["states"]
        state = next(s["id"] for s in states if s["name"] == "В производстве")
        result = self.panel.search({"state": state})
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["missing"][0]["name"], "Заказ 4")

    def test_missing_relation_is_unknown(self):
        with self.assertRaises(AppError):
            linked({})
        self.assertTrue(linked({"demands": {"meta": {"size": 1}}}))
        self.assertFalse(linked({"demands": []}))

    def test_stock_aggregates_duplicate_items(self):
        p = {"quantity": 3, "assortment": {"meta": {"href": "x", "type": "product"}},
             "stock": {"available": 5}}
        self.assertEqual(stock_decision([p, p]), "дефицит")
        self.assertNotEqual(stock_decision([p], True), "достаточно")
        self.assertNotEqual(stock_decision([{"quantity": 1}]), "достаточно")

    def test_preview_confirmation_and_creation(self):
        preview = self.panel.preview({"ids": self.ids, "moment": self.moment})
        self.assertEqual([r.get("action") for r in preview["rows"][:2]], ["провести", "черновик"])
        self.assertIn("error", preview["rows"][2])
        with self.assertRaises(AppError):
            self.panel.execute({"preview": preview["preview"]})
        report = self.panel.execute({"preview": preview["preview"], "confirm": True})["report"]
        self.assertEqual([r["mode"] for r in report], ["проведена", "непроведена"])
        self.assertTrue(self.client.data[self.ids[0]]["demands"][0]["applicable"])
        self.assertFalse(self.client.data[self.ids[1]]["demands"][0]["applicable"])
        with self.assertRaises(AppError):
            self.panel.execute({"preview": preview["preview"], "confirm": True})

    def test_changed_order_is_not_created(self):
        preview = self.panel.preview({"ids": self.ids[:1], "moment": self.moment})
        self.client.data[self.ids[0]]["positions"][0]["quantity"] = 99
        report = self.panel.execute({"preview": preview["preview"], "confirm": True})["report"]
        self.assertIn("error", report[0])
        self.assertFalse(self.client.data[self.ids[0]]["demands"])

    def test_existing_shipment_rechecked(self):
        preview = self.panel.preview({"ids": self.ids[:1], "moment": self.moment})
        self.client.data[self.ids[0]]["demands"].append({"name": "external"})
        report = self.panel.execute({"preview": preview["preview"], "confirm": True})["report"]
        self.assertIn("error", report[0])
        self.assertEqual(len(self.client.data[self.ids[0]]["demands"]), 1)

    def test_uncertain_write_blocks_retry(self):
        def fail(*args):
            raise AppError("сеть")
        self.client.create = fail
        preview = self.panel.preview({"ids": self.ids[:1], "moment": self.moment})
        report = self.panel.execute({"preview": preview["preview"], "confirm": True})["report"]
        self.assertIn("неизвестен", report[0]["error"])
        preview = self.panel.preview({"ids": self.ids[:1], "moment": self.moment})
        report = self.panel.execute({"preview": preview["preview"], "confirm": True})["report"]
        self.assertIn("Предыдущая попытка", report[0]["error"])

    def test_invalid_date(self):
        with self.assertRaises(AppError):
            moment_value("2026-02-31T12:00")

class AdapterTests(unittest.TestCase):
    def test_optional_order_links_do_not_scan_all_demands(self):
        from app import MoySklad
        c = MoySklad()
        calls = []
        def rows(path):
            calls.append(path)
            return [{"id": "a", "shippedSum": 0}, {"id": "b", "shippedSum": 50},
                    {"id": "c", "demands": [{"meta": {"href": "d"}}]}]
        c.rows = rows
        orders = c.orders("", "", "2026-12-29")
        self.assertEqual(len(calls), 1)
        self.assertIn("deliveryPlannedMoment", calls[0])
        self.assertFalse(linked(orders[0]))
        self.assertTrue(linked(orders[1]))
        self.assertTrue(linked(orders[2]))

    def test_gzip_response(self):
        import gzip
        import os
        from unittest.mock import patch, MagicMock
        from app import MoySklad
        response = MagicMock()
        response.__enter__.return_value = response
        response.headers = {"Content-Encoding": "gzip"}
        response.read.return_value = gzip.compress(b'{"rows":[]}')
        with patch.dict(os.environ, {"MS_TOKEN": "test"}), patch("urllib.request.urlopen", return_value=response) as call:
            self.assertEqual(MoySklad().request("entity/customerorder"), {"rows": []})
        request = call.call_args.args[0]
        self.assertEqual(request.get_header("Accept-encoding"), "gzip")

    def test_state_metadata_variants(self):
        from app import MoySklad
        c = MoySklad()
        c.request = lambda path: {"rows": []} if "counterparty" in path else {"states": {"rows": [{"id": "s", "name": "S"}]}}
        self.assertEqual(c.options("")["states"][0]["id"], "s")

    def test_production_state_is_not_duplicated(self):
        from app import with_production_state, PRODUCTION_STATE
        self.assertEqual(with_production_state([])[0]["id"], PRODUCTION_STATE)
        self.assertEqual(len(with_production_state([{"id": "real", "name": "В производстве"}])), 1)

    def test_template_requires_positions(self):
        from app import MoySklad
        c = MoySklad()
        calls = []
        c.request = lambda *args: calls.append(args) or {}
        with self.assertRaises(AppError):
            c.create({"meta": {"href": "order"}}, "2026-12-29 12:00:00.000", True)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][2], "PUT")

    def test_unknown_store_does_not_use_global_stock(self):
        from app import MoySklad
        c = MoySklad()
        c.rows = lambda path: []
        positions = [{"quantity": 1, "stock": {"available": 100},
                      "assortment": {"meta": {"href": "x", "type": "product"}}}]
        result = c.stock_positions({"store": {"meta": {"href": "missing"}}}, positions)
        self.assertNotEqual(stock_decision(result), "достаточно")

    def test_template_creation_preserves_business_fields(self):
        from app import MoySklad
        c = MoySklad()
        calls = []
        def request(path, body, method):
            calls.append((path, body, method))
            if method == "PUT":
                return {"positions": {"rows": [{"quantity": 2, "price": 100,
                        "discount": 5, "assortment": {"meta": {"href": "product"}}}]}}
            return {"name": "shipment"}
        c.request = request
        c.create({"meta": {"href": "order"}}, "2026-12-29 12:00:00.000", False)
        self.assertEqual(calls[1][0], "entity/demand")
        self.assertFalse(calls[1][1]["applicable"])
        self.assertEqual(calls[1][1]["positions"][0]["discount"], 5)


if __name__ == "__main__":
    unittest.main()

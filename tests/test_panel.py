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
    def test_timing_labels_do_not_include_ids_or_query(self):
        from app import endpoint_label
        self.assertEqual(endpoint_label("entity/customerorder/private-id/positions?token=secret"),
                         "entity/customerorder/positions")
        self.assertEqual(endpoint_label("report/stock/bystore?filter=private"), "report/stock/bystore")

    def test_timing_is_opt_in(self):
        import io
        import os
        from contextlib import redirect_stderr
        from unittest.mock import patch
        from app import timed
        output = io.StringIO()
        with patch.dict(os.environ, {"MS_TIMINGS": "0"}), redirect_stderr(output):
            with timed("test"):
                pass
        self.assertEqual(output.getvalue(), "")
        with patch.dict(os.environ, {"MS_TIMINGS": "1"}), redirect_stderr(output):
            with timed("test"):
                pass
        self.assertIn("[timing] test:", output.getvalue())

    def test_preview_cache_reuses_agent_links_but_fresh_checks_do_not(self):
        from app import BASE, MoySklad
        c = MoySklad()
        agent = BASE + "entity/counterparty/22222222-2222-2222-2222-222222222222"
        ids = ["11111111-1111-1111-1111-111111111111", "33333333-3333-3333-3333-333333333333"]
        calls = []
        c.request = lambda path: {"agent": {"meta": {"href": agent}}}
        c.rows = lambda path: calls.append(path) or []
        cache = {}
        for oid in ids:
            c.order(oid, cache)
        self.assertEqual(len(calls), 1)
        c.order(ids[0])  # A write-time check must bypass the preview cache.
        self.assertEqual(len(calls), 2)

    def test_stock_cache_is_shared_across_stores_and_products(self):
        from app import BASE, MoySklad
        c = MoySklad()
        stores = [{"name": n, "meta": {"href": n}} for n in ("A", "B")]
        product = BASE + "entity/product/11111111-1111-1111-1111-111111111111"
        positions = [{"quantity": 1, "assortment": {"meta": {"href": product, "type": "product"}}}]
        calls = []
        def rows(path):
            calls.append(path)
            if path == "entity/store":
                return stores
            return [{"meta": {"href": product}, "stockByStore": [
                {"name": "A", "stock": 10, "reserve": 2},
                {"name": "B", "stock": 4, "reserve": 1}]}]
        c.rows = rows
        cache = {}
        a = c.stock_positions({"store": {"meta": {"href": "A"}}}, positions, cache)
        b = c.stock_positions({"store": {"meta": {"href": "B"}}}, positions, cache)
        self.assertEqual(a[0]["stock"]["available"], 8)
        self.assertEqual(b[0]["stock"]["available"], 3)
        self.assertEqual(len(calls), 2)
        c.stock_positions({"store": {"meta": {"href": "A"}}}, positions)
        self.assertEqual(len(calls), 4)

    def test_order_links_use_agent_filter_and_match_exact_order(self):
        from app import BASE, MoySklad
        from urllib.parse import parse_qs, urlsplit
        c = MoySklad()
        oid = "11111111-1111-1111-1111-111111111111"
        aid = "22222222-2222-2222-2222-222222222222"
        agent = BASE + "entity/counterparty/" + aid
        c.request = lambda path: {"agent": {"meta": {"href": agent}}}
        def demands(path):
            self.assertEqual(parse_qs(urlsplit(path).query)["filter"], ["agent=" + agent])
            return [{"customerOrder": {"meta": {"href": BASE + "entity/customerorder/" + oid}}},
                    {"customerOrder": {"meta": {"href": BASE + "entity/customerorder/other"}}}]
        c.rows = demands
        self.assertEqual(len(c.order(oid)["demands"]), 1)

    def test_order_links_fail_closed_without_agent(self):
        from app import MoySklad
        c = MoySklad()
        c.request = lambda path: {}
        with self.assertRaises(AppError):
            c.order("11111111-1111-1111-1111-111111111111")

    def test_positive_shipped_sum_blocks_even_if_links_missing(self):
        from app import BASE, MoySklad
        c = MoySklad()
        c.request = lambda path: {"agent": {"meta": {"href": BASE + "entity/counterparty/22222222-2222-2222-2222-222222222222"}}, "shippedSum": 10}
        c.rows = lambda path: []
        self.assertTrue(linked(c.order("11111111-1111-1111-1111-111111111111")))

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
        address = "Москва, ул. Тверская, 1"
        full_address = {"city": "Москва", "street": "Тверская", "house": "1"}
        for post, fields, address_key, expected_address in (
            (False, {"shipmentAddress": address, "shipmentAddressFull": {}}, "shipmentAddress", address),
            (True, {"shipmentAddress": address, "shipmentAddressFull": full_address},
             "shipmentAddressFull", full_address),
        ):
            with self.subTest(post=post):
                order = {"meta": {"href": "order"}, "description": "СДЭК ПВЗ\nПозвонить заранее", **fields}
                c.create(order, "2026-12-29 12:00:00.000", post)
                path, payload, method = calls[-1]
                self.assertEqual((path, method), ("entity/demand", "POST"))
                self.assertEqual(payload["applicable"], post)
                self.assertEqual(payload["positions"][0]["discount"], 5)
                self.assertEqual(payload["description"], order["description"])
                self.assertEqual(payload[address_key], expected_address)
                self.assertEqual({"shipmentAddress", "shipmentAddressFull"} & payload.keys(), {address_key})


if __name__ == "__main__":
    unittest.main()

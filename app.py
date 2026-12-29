"""Local MoySklad shipment preparation panel. Python 3.9+, no dependencies."""
import argparse
import hashlib
import gzip
import json
import os
import sys
import sqlite3
import time
import threading
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BASE = "https://api.moysklad.ru/api/remap/1.2/"


class AppError(Exception):
    pass


@contextmanager
def timed(label):
    start = time.monotonic()
    try:
        yield
    finally:
        if os.environ.get("MS_TIMINGS") == "1":
            print(f"[timing] {label}: {time.monotonic() - start:.3f}s", file=sys.stderr, flush=True)


def endpoint_label(path):
    # Never log query strings, identifiers, credentials or response bodies.
    parts = urllib.parse.urlsplit(path).path.split("/")
    if parts[0] == "entity" and len(parts) >= 2:
        suffix = "/positions" if len(parts) > 3 and parts[3] == "positions" else ""
        return "entity/" + parts[1] + suffix
    if parts[:3] == ["report", "stock", "bystore"]:
        return "report/stock/bystore"
    return "other"


def identity(value):
    return str(uuid.UUID(str(value)))


def ref(value):
    return {"meta": value["meta"]}


def linked(order):
    """Treat missing or unrecognised relation data as unknown."""
    if (order.get("shippedSum") or 0) > 0:
        return True
    if "demands" not in order:
        raise AppError("API не вернул связи отгрузок")
    value = order["demands"]
    if isinstance(value, list):
        return bool(value)
    if isinstance(value, dict):
        size = (value.get("meta") or {}).get("size")
        if isinstance(size, int) and size > 0:
            return True
        if isinstance(value.get("rows"), list):
            return bool(value["rows"])
        if size == 0:
            return False
    raise AppError("Не удалось определить наличие отгрузок")


def stock_decision(positions, store_present=False):
    """Conservative decision. Global stock cannot establish stock at a specific store."""
    needed = defaultdict(Decimal)
    available = {}
    unknown = False
    for p in positions:
        a = p.get("assortment", {}).get("meta", {})
        if a.get("type") == "service":
            continue
        key = a.get("href")
        qty = Decimal(str(p.get("quantity", 0)))
        if not key or qty <= 0:
            unknown = True
            continue
        needed[key] += qty
        v = (p.get("stock") or {}).get("available")
        if not isinstance(v, (int, float)):
            unknown = True
        else:
            available[key] = min(available.get(key, Decimal(str(v))), Decimal(str(v)))
    shortage = any(q > available[k] for k, q in needed.items() if k in available)
    if shortage:
        return "дефицит"
    if unknown or store_present or not positions:
        return "нет подтверждённых остатков склада"
    return "достаточно"


PRODUCTION_STATE = "production-name"
PRODUCTION_LABEL = "В производстве"


def with_production_state(states):
    result = [{"id": s["id"], "name": s["name"]} for s in states]
    if not any(s["name"].strip().casefold() == PRODUCTION_LABEL.casefold() for s in result):
        result.append({"id": PRODUCTION_STATE, "name": PRODUCTION_LABEL})
    return result


class MoySklad:
    demo = False

    def request(self, path, body=None, method=None):
        token = os.environ.get("MS_TOKEN", "")
        if not token:
            raise AppError("Не задан MS_TOKEN")
        req = urllib.request.Request(
            BASE + path,
            data=None if body is None else json.dumps(body).encode(),
            headers={"Authorization": "Bearer " + token, "Content-Type": "application/json;charset=utf-8",
                     "Accept": "application/json;charset=utf-8", "Accept-Encoding": "gzip"},
            method=method)
        try:
            with timed((method or ("POST" if body is not None else "GET")) + " " + endpoint_label(path)), urllib.request.urlopen(req, timeout=30) as response:
                raw = response.read()
                if response.headers.get("Content-Encoding", "").lower() == "gzip":
                    raw = gzip.decompress(raw)
                return json.loads(raw)
        except (urllib.error.URLError, ValueError, TimeoutError) as exc:
            code = getattr(exc, "code", "сеть")
            raise AppError("Ошибка МойСклад (" + str(code) + ")") from None

    def rows(self, path):
        result = []
        # Demand lists do not use expand or fields. Other endpoints need limit <= 100.
        limit = 500 if path.startswith("entity/demand?") else 100
        while True:
            sep = "&" if "?" in path else "?"
            page = self.request(path + sep + urllib.parse.urlencode({"limit": limit, "offset": len(result)}))
            rows = page.get("rows")
            if not isinstance(rows, list):
                raise AppError("Некорректный список API")
            result.extend(rows)
            size = page.get("meta", {}).get("size")
            if isinstance(size, int) and len(result) < size and not rows:
                raise AppError("API вернул неполную выборку. Повторите проверку")
            if not rows or (isinstance(size, int) and len(result) >= size) or (size is None and len(rows) < limit):
                return result
            if len(result) >= 10000:
                raise AppError("Слишком много записей. Уточните фильтры")

    def options(self, query):
        agents = self.request("entity/counterparty?" + urllib.parse.urlencode({"search": query, "limit": 100}))["rows"]
        states = self.request("entity/customerorder/metadata")["states"]
        if isinstance(states, dict):
            states = states.get("rows", [])
        return {"agents": [{"id": a["id"], "name": a["name"]} for a in agents],
                "states": with_production_state(states)}

    @staticmethod
    def parent_id(demand):
        href = (demand.get("customerOrder") or {}).get("meta", {}).get("href", "")
        return urllib.parse.urlsplit(href).path.rstrip("/").split("/")[-1] if href else None

    def orders(self, agent, state, planned=""):
        filters = []
        if planned:
            day = planned[:10]
            if len(planned) == 10:
                filters.extend(["deliveryPlannedMoment>=" + day + " 00:00:00",
                                "deliveryPlannedMoment<=" + day + " 23:59:59.999"])
            else:
                minute = planned.replace("T", " ")
                filters.extend(["deliveryPlannedMoment>=" + minute + ":00",
                                "deliveryPlannedMoment<=" + minute + ":59.999"])
        if agent:
            filters.append("agent=" + BASE + "entity/counterparty/" + identity(agent))
        if state == PRODUCTION_STATE:
            filters.append("state.name=" + PRODUCTION_LABEL)
        elif state:
            filters.append("state=" + BASE + "entity/customerorder/metadata/states/" + identity(state))
        orders = self.rows("entity/customerorder?" + urllib.parse.urlencode({"filter": ";".join(filters), "expand": "agent"}))
        for order in orders:
            self.normalize_links(order)
        return orders

    @staticmethod
    def normalize_links(order):
        # The API omits empty optional relation arrays. A positive shipped sum
        # is also sufficient to exclude an order if the relation is omitted.
        if "demands" not in order:
            order["demands"] = [{"linked": True}] if (order.get("shippedSum") or 0) > 0 else []
        return order

    def agent_name(self, order):
        agent = order.get("agent") or {}
        if isinstance(agent.get("name"), str):
            return agent["name"]
        href = agent.get("meta", {}).get("href", "")
        if not href:
            raise AppError("Не удалось определить контрагента заказа")
        aid = identity(urllib.parse.urlsplit(href).path.rstrip("/").split("/")[-1])
        return self.request("entity/counterparty/" + aid)["name"]

    def order(self, oid, cache=None):
        oid = identity(oid)
        # Positions and stock are loaded separately with pagination.
        order = self.request("entity/customerorder/" + oid)
        if "demands" in order or (order.get("shippedSum") or 0) > 0:
            return self.normalize_links(order)

        # A link can only be made after the order exists. Check demand updates
        # (including links added to old drafts), never the business document date.
        agent = (order.get("agent") or {}).get("meta", {}).get("href", "")
        prefix = BASE + "entity/counterparty/"
        try:
            if not agent.startswith(prefix):
                raise ValueError
            agent = prefix + identity(agent[len(prefix):].rstrip("/"))
        except (AttributeError, ValueError):
            raise AppError("Не удалось определить контрагента для проверки дублей") from None
        try:
            created = datetime.fromisoformat(order["created"])
            since = created.date().isoformat() + " 00:00:00"
        except (KeyError, ValueError, TypeError):
            since = ""  # Fall back to the full history if the timestamp is unavailable.

        key = ("demands", agent)
        previous = cache.get(key) if cache is not None else None
        if previous is not None and previous[0] <= since:
            linked_orders = previous[1]
        else:
            filters = ["agent=" + agent]
            if since:
                filters.append("updated>=" + since)
            # Extend a preview's coverage only over the previously unseen days.
            if previous is not None:
                filters.append("updated<" + previous[0])
            query = urllib.parse.urlencode({"filter": ";".join(filters)})
            demands = self.rows("entity/demand?" + query)
            linked_orders = previous[1] if previous is not None else set()
            for demand in demands:
                parent = self.parent_id(demand)
                if parent:
                    linked_orders.add(parent)
            if cache is not None:
                cache[key] = (since, linked_orders)
        order["demands"] = [{"linked": True}] if oid in linked_orders else []
        return order

    def positions(self, oid):
        return self.rows("entity/customerorder/" + identity(oid) + "/positions?fields=stock")

    def stock_positions(self, order, positions, cache=None):
        # The stock report supplies per-store quantities. If the report cannot
        # identify the store or product unambiguously, leave stock unknown.
        clean = [{k: v for k, v in p.items() if k != "stock"} for p in positions]
        store = (order.get("store") or {}).get("meta", {}).get("href")
        if not store:
            return clean
        try:
            store_key = ("stores",)
            if cache is not None and store_key in cache:
                stores = cache[store_key]
            else:
                stores = self.rows("entity/store")
                if cache is not None:
                    cache[store_key] = stores
            matches = [s for s in stores if s.get("meta", {}).get("href") == store]
            if len(matches) != 1:
                return clean
            name = matches[0]["name"]
            if sum(s.get("name") == name for s in stores) != 1:
                return clean
        except AppError:
            return clean
        balances = {} if cache is None else cache
        # Fetch distinct products concurrently, with a small bound below the
        # API's per-user concurrency limit. The enclosing panel serializes jobs.
        products = {}
        for p in positions:
            a = p.get("assortment", {}).get("meta", {})
            href, kind = a.get("href"), a.get("type")
            if href and kind in ("product", "variant") and ("stock", href) not in balances:
                products[href] = kind

        def fetch_balance(product):
            href, kind = product
            result = {}
            try:
                query = urllib.parse.urlencode({"filter": kind + "=" + href})
                for row in self.rows("report/stock/bystore?" + query):
                    rh = row.get("meta", {}).get("href", "")
                    if urllib.parse.urlsplit(rh).path != urllib.parse.urlsplit(href).path:
                        continue
                    for balance in row.get("stockByStore", []):
                        store_name = balance.get("name")
                        stock, reserve = balance.get("stock"), balance.get("reserve")
                        if store_name and isinstance(stock, (int, float)) and isinstance(reserve, (int, float)):
                            result[store_name] = stock - reserve
            except AppError:
                return {}  # Unknown stock must never permit posting.
            return result

        if products:
            with ThreadPoolExecutor(max_workers=3) as pool:
                for href, result in zip(products, pool.map(fetch_balance, products.items())):
                    balances[("stock", href)] = result
        enriched = []
        for p in positions:
            item = dict(p)
            a = p.get("assortment", {}).get("meta", {})
            item.pop("stock", None)  # Global stock is not a store balance.
            href, kind = a.get("href"), a.get("type")
            if href and kind in ("product", "variant"):
                key = ("stock", href)
                if name in balances.get(key, {}):
                    item["stock"] = {"available": balances[key][name]}
            enriched.append(item)
        return enriched

    def create(self, order, moment, post):
        template = self.request("entity/demand/new", {"customerOrder": ref(order)}, "PUT")
        allowed = ("organization", "agent", "store", "customerOrder", "positions", "vatEnabled",
                   "vatIncluded", "contract", "project", "description", "salesChannel", "rate")
        payload = {k: template[k] for k in allowed if k in template}
        if isinstance(order.get("description"), str):
            payload["description"] = order["description"]
        full_address = order.get("shipmentAddressFull")
        if isinstance(full_address, dict) and any(full_address.values()):
            payload["shipmentAddressFull"] = full_address
        elif isinstance(order.get("shipmentAddress"), str):
            payload["shipmentAddress"] = order["shipmentAddress"]

        positions = payload.get("positions")
        if isinstance(positions, dict):
            positions = positions.get("rows")
        if not isinstance(positions, list) or not positions:
            raise AppError("Шаблон не содержит позиций. Создание остановлено")
        payload["positions"] = [
            {k: p[k] for k in ("quantity", "price", "discount", "vat", "vatEnabled", "assortment")
             if k in p} for p in positions
        ]
        payload["customerOrder"] = ref(order)
        payload["moment"] = moment
        payload["applicable"] = post
        return self.request("entity/demand", payload, "POST")


class Demo:
    demo = True

    def __init__(self):
        self.data = {}
        for n, qty, stock, shipped in [(1, 3, 10, False), (2, 8, 2, False), (3, 2, 5, True)]:
            oid = str(uuid.UUID(int=n))
            self.data[oid] = {
                "id": oid, "name": "Заказ " + str(n), "updated": "v1",
                "deliveryPlannedMoment": "2026-12-29 12:00:00.000",
                "demands": [{"id": "existing"}] if shipped else [],
                "agentId": "agent-1", "stateId": "state-1",
                "positions": [{"quantity": qty, "assortment": {"meta": {"href": "demo:" + str(n), "type": "product"}},
                               "stock": {"available": stock}}]}

        oid = str(uuid.UUID(int=4))
        self.data[oid] = {**self.data[str(uuid.UUID(int=1))], "id": oid,
                          "name": "Заказ 4", "agentId": "shop", "stateId": "state-production", "demands": []}

    def options(self, query):
        agents = [{"id": "agent-1", "name": "Тестовый контрагент"},
                  {"id": "shop", "name": "Интернет-магазин"}]
        return {"agents": [a for a in agents if query.casefold() in a["name"].casefold()],
                "states": [{"id": "state-1", "name": "Готов к отгрузке"},
                           {"id": "state-production", "name": PRODUCTION_LABEL}]}

    def agent_name(self, order):
        return {"agent-1": "Тестовый контрагент", "shop": "Интернет-магазин"}[order["agentId"]]

    def orders(self, agent, state, planned=""):
        return [o for o in self.data.values() if (not agent or o["agentId"] == agent) and (not state or o["stateId"] == state)]

    def order(self, oid):
        return self.data[oid]

    def positions(self, oid):
        return self.data[oid]["positions"]

    def create(self, order, moment, post):
        order["demands"].append({"moment": moment, "applicable": post})
        return {"name": "Демо " + order["name"]}


def planned_match(order, planned):
    if not planned:
        return True
    value = str(order.get("deliveryPlannedMoment") or "").replace(" ", "T")
    return value[:len(planned)] == planned


def fingerprint(order, positions):
    data = {"order": order, "positions": positions}
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def moment_value(value):
    try:
        dt = datetime.strptime(value, "%Y-%m-%dT%H:%M")
        return dt.strftime("%Y-%m-%d %H:%M:00.000")
    except (ValueError, TypeError):
        raise AppError("Укажите дату и время отгрузки") from None


class Panel:
    def __init__(self, client, journal, allow_writes=False):
        self.client = client
        self.allow_writes = allow_writes or client.demo
        self.lock = threading.RLock()
        self.db = sqlite3.connect(journal, check_same_thread=False)
        self.db.execute("CREATE TABLE IF NOT EXISTS attempts (id TEXT PRIMARY KEY, result TEXT NOT NULL)")
        self.db.commit()
        self.previews = {}

    def search(self, data):
        agent, state, planned = data.get("agent", ""), data.get("state", ""), data.get("planned", "")
        if planned:
            if len(planned) == 10:
                try:
                    datetime.strptime(planned, "%Y-%m-%d")
                except ValueError:
                    raise AppError("Некорректная плановая дата") from None
            else:
                moment_value(planned)
        excluded = str(data.get("excludeAgent") or "").strip().casefold()
        included = str(data.get("agentContains") or "").strip().casefold()
        found, names = [], {}
        for o in self.client.orders(agent, state, planned):
            if not planned_match(o, planned):
                continue
            if excluded or included:
                key = json.dumps(o.get("agent") or o.get("agentId"), sort_keys=True)
                if key not in names:
                    names[key] = self.client.agent_name(o).casefold()
                if excluded and excluded in names[key]:
                    continue
                if included and included not in names[key]:
                    continue
            found.append(o)
        missing, unknown = [], []
        for o in found:
            try:
                if not linked(o):
                    missing.append({"id": o["id"], "name": o["name"],
                                    "planned": o.get("deliveryPlannedMoment", "")})
            except AppError:
                unknown.append(o.get("name", o.get("id")))
        return {"total": len(found), "missing": missing, "unknown": unknown}

    def inspect(self, oid, cache=None):
        try:
            with timed("Проверка заказа и связей"):
                o = self.client.order(oid, cache) if isinstance(self.client, MoySklad) else self.client.order(oid)
        except AppError as exc:
            raise AppError("Проверка заказа и связанных отгрузок: " + str(exc)) from None
        if linked(o):
            raise AppError("Отгрузка уже существует")
        try:
            with timed("Позиции"):
                positions = self.client.positions(oid)
        except AppError as exc:
            raise AppError("Получение позиций заказа: " + str(exc)) from None
        if not positions:
            raise AppError("В заказе нет позиций")
        if not self.client.demo:
            with timed("Остатки"):
                positions = self.client.stock_positions(o, positions, cache)
            decision = stock_decision(positions, not bool(o.get("store")))
        else:
            decision = stock_decision(positions)
        return o, positions, decision

    def preview(self, data):
        moment = moment_value(data.get("moment"))
        ids = list(dict.fromkeys(data.get("ids", [])))
        if not ids or len(ids) > 100:
            raise AppError("Выберите от 1 до 100 заказов")
        snapshots, rows, cache = {}, [], {}
        for oid in ids:
            try:
                o, positions, decision = self.inspect(oid, cache)
                snapshots[oid] = fingerprint(o, positions)
                rows.append({"id": oid, "name": o["name"], "stock": decision,
                             "action": "провести" if decision == "достаточно" else "черновик"})
            except AppError as exc:
                rows.append({"id": oid, "error": str(exc)})
        key = str(uuid.uuid4())
        self.previews = {k: v for k, v in self.previews.items() if v["expires"] > time.time()}
        self.previews[key] = {"snapshots": snapshots, "moment": moment, "expires": time.time() + 600}
        return {"preview": key, "rows": rows, "moment": moment, "writable": self.allow_writes}

    def execute(self, data):
        if not self.allow_writes:
            raise AppError("Запись отключена на локальном сервере")
        if data.get("confirm") is not True:
            raise AppError("Требуется подтверждение")
        preview = self.previews.pop(data.get("preview"), None)
        if not preview or preview["expires"] < time.time():
            raise AppError("Предпросмотр устарел")
        report = []
        for oid, snapshot in preview["snapshots"].items():
            try:
                prior = self.db.execute("SELECT result FROM attempts WHERE id=?", (oid,)).fetchone()
                if prior:
                    raise AppError("Предыдущая попытка требует сверки: " + prior[0])
                o, positions, decision = self.inspect(oid)
                if fingerprint(o, positions) != snapshot:
                    raise AppError("Заказ или остатки изменились. Повторите предпросмотр")
                # Record intent before the request. An uncertain response requires reconciliation.
                self.db.execute("INSERT INTO attempts VALUES (?, ?)", (oid, "неопределённый результат"))
                self.db.commit()
                try:
                    result = self.client.create(o, preview["moment"], decision == "достаточно")
                except AppError:
                    raise AppError("Результат записи неизвестен. Сверьте МойСклад перед повтором") from None
                label = result.get("name", "создано")
                self.db.execute("UPDATE attempts SET result=? WHERE id=?", (label, oid))
                self.db.commit()
                report.append({"id": oid, "name": o["name"], "result": label,
                               "mode": "проведена" if decision == "достаточно" else "непроведена"})
            except AppError as exc:
                report.append({"id": oid, "error": str(exc)})
        return {"report": report}


class Handler(BaseHTTPRequestHandler):
    panel = None
    timeout = 20

    def reply(self, body, status=200, content_type="application/json; charset=utf-8"):
        payload = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        path = urllib.parse.urlsplit(self.path)
        if path.path in ("/", "/app.js", "/style.css"):
            name, mime = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
                          "/style.css": ("style.css", "text/css")}[path.path]
            return self.reply((ROOT / "static" / name).read_bytes(), content_type=mime + "; charset=utf-8")
        try:
            if path.path == "/api/options":
                q = urllib.parse.parse_qs(path.query).get("q", [""])[0]
                return self.reply({**self.panel.client.options(q), "demo": self.panel.client.demo,
                                   "writable": self.panel.allow_writes})
            self.reply({"error": "Не найдено"}, 404)
        except AppError as exc:
            self.reply({"error": str(exc)}, 400)

    def do_POST(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 100000:
                raise AppError("Некорректный запрос")
            data = json.loads(self.rfile.read(length))
            actions = {"/api/search": self.panel.search, "/api/preview": self.panel.preview,
                       "/api/execute": self.panel.execute}
            if self.path not in actions:
                return self.reply({"error": "Не найдено"}, 404)
            with self.panel.lock:
                result = actions[self.path](data)
            self.reply(result)
        except (AppError, ValueError, KeyError, TypeError) as exc:
            self.reply({"error": str(exc) if isinstance(exc, AppError) else "Некорректные данные"}, 400)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true", help="Read from MoySklad instead of demo")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    state = ROOT / ".local"
    state.mkdir(exist_ok=True)
    Handler.panel = Panel(MoySklad() if args.live else Demo(),
                          str(state / "live.sqlite" if args.live else ":memory:"),
                          os.environ.get("MS_ALLOW_WRITES") == "1")
    print("Откройте http://127.0.0.1:" + str(args.port), flush=True)
    ThreadingHTTPServer(("127.0.0.1", args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()

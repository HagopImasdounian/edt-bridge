"""Tests for "minimise": keeping less of each customer. Standard library only, fake data only.

Run from the repo root:   python3 -m unittest discover -s tests -v
"""

import contextlib
import hashlib
import http.server
import io
import json
import os
import sqlite3
import tempfile
import threading
import unittest
from unittest import mock

from test_bridge import Env, base_customers, base_items, cust, eb, item

try:
    from sqlcipher3 import dbapi2 as _sqlcipher
except ImportError:
    _sqlcipher = None

S = "ItemVendStyleCode"
OLD = "2000-01-01T00:00:00+00:00"


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


class Sink:
    """A local webhook that records every event and answers with a chosen status."""

    def __init__(self, case):
        self.events, self.status = [], 200
        sink = self

        class Hook(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if sink.status == 200:
                    sink.events.extend(body["events"])
                self.send_response(sink.status)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, *a):
                pass
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Hook)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        case.addCleanup(server.server_close)
        case.addCleanup(server.shutdown)
        self.dest = {"name": "hook", "type": "webhook", "url": f"http://127.0.0.1:{server.server_address[1]}/edt",
                     "events": ["sale"], "batch_size": 50}

    def sales(self, key=None):
        return [e["data"] for e in self.events if e["event"] == "sale" and (key is None or e["key"] == key)]


class MinimiseCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.sink = Sink(self)
        eb._dupes.update(stamp=None, value=None)

    def env(self, enabled=True, **m):
        return Env(tempfile.mkdtemp(dir=self._tmp.name), destinations=[self.sink.dest],
                   minimise=dict({"enabled": enabled}, **m))

    def customer(self, env, key):
        db = env.db()
        try:
            r = db.execute("SELECT * FROM customers WHERE customer_key=?", (key,)).fetchone()
            return dict(r, data=json.loads(r["data"]), ids=json.loads(r["ids"]) if r["ids"] else None)
        finally:
            db.close()

    def age(self, env, sql="UPDATE customers SET sent_at=? WHERE sent_at IS NOT NULL", args=(OLD,)):
        db = env.db()
        db.execute(sql, args)
        db.commit()
        db.close()

    def reduced(self, **m):
        """An env where the customers a destination acknowledged are already minimal."""
        env = self.env(**m)
        self.assertTrue(env.ingest())
        self.age(env)
        self.assertTrue(eb.run_once(env.cfg))
        return env


class TestOffByDefault(MinimiseCase):
    def test_nothing_changes_when_the_setting_is_absent_or_off(self):
        self.assertFalse(eb.EXAMPLE_CONFIG["minimise"]["enabled"])
        for env in (Env(tempfile.mkdtemp(dir=self._tmp.name), destinations=[self.sink.dest]), self.env(enabled=False)):
            self.assertFalse(eb.minimise_cfg(env.cfg)["enabled"])
            self.assertTrue(env.ingest())
            c = self.customer(env, "001-1001")
            self.assertEqual((c["level"], c["ids"]), (0, None))
            self.assertEqual(c["data"]["Addresses"][0]["PairValue"]["AddressStreet"], " 1  Fake St ")
            self.assertNotIn("_edt", c["data"])
            self.age(env)
            eb.run_once(env.cfg)
            self.assertEqual(self.customer(env, "001-1001")["level"], 0)
            self.assertTrue(os.path.exists(os.path.join(env.inbox, "completed", "FullCustomerList.json")))
        sale = self.sink.sales("001-S5001")[0]
        self.assertEqual(sale["customer"], {"key": "001-1001", "first_name": "JANE", "last_name": "DOE",
                                            "email": "Jane.Doe@Example.com", "phone": "416-555-0101"})

    def test_only_true_turns_it_on(self):
        for value in ("yes", 1, "true", None, {}):
            self.assertFalse(eb.minimise_cfg({"minimise": {"enabled": value}})["enabled"])
        self.assertFalse(eb.minimise_cfg({"minimise": "on"})["enabled"])
        m = eb.minimise_cfg({"minimise": {"enabled": True, "raw_days": -3, "idle_days": "90"}})
        self.assertEqual((m["enabled"], m["raw_days"], m["idle_days"], m["last_name"]), (True, 7, 0, "until_sent"))

    def test_the_command_refuses_when_off(self):
        env = self.env(enabled=False)
        env.ingest()
        with self.assertRaises(SystemExit):
            eb.cmd_minimise(env.cfg, True)
        self.assertEqual(self.customer(env, "001-1001")["level"], 0)


class TestHashes(unittest.TestCase):
    def test_the_hashes_follow_the_ad_platform_rules(self):
        rec = cust("k", "  Jane ", "DOE", ["Jane.Doe+Shop@GoogleMail.com ", "not-an-email", "J@Example.com"],
                   ["(416) 555-0101", "555-0100"],
                   Addresses=[{"Key": "a", "PairValue": {"AddressCity": " St. John's ", "AddressState": "NL"}}])
        ids = eb.customer_ids(rec["PairValue"], {"phone_country_code": "1"})
        self.assertEqual(ids["em"], [sha("jane.doe+shop@googlemail.com"), sha("j@example.com")])
        self.assertEqual(ids["em_canon"], [sha("janedoe@gmail.com"), sha("j@example.com")])
        self.assertEqual(ids["ph"], [sha("14165550101")])
        self.assertEqual(ids["ph_e164"], [sha("+14165550101")])
        self.assertEqual((ids["fn"], ids["ln"]), (sha("jane"), sha("doe")))
        self.assertEqual(ids["ct"], [sha("stjohns")])
        empty = eb.customer_ids({}, {})
        self.assertEqual((empty["em"], empty["ph"], empty["fn"], empty["ln"], empty["ct"]), ([], [], None, None, []))


class TestIngest(MinimiseCase):
    def test_a_customer_is_stored_without_street_city_or_notes(self):
        env = self.env()
        customers = base_customers()
        customers[1]["PairValue"].update(CustomerBirthDate="1980-01-01", CustomerNotes="likes fake rubies",
                                         CustomerLicenseNo="D000-FAKE", CustomerSSNO="000-00-0000")
        customers[1]["PairValue"]["Emails"][0]["PairValue"]["EmailSendPromo"] = True
        self.assertTrue(env.ingest(customers=customers))
        c = self.customer(env, "001-1001")
        self.assertEqual(c["level"], 1)
        text = json.dumps(c["data"])
        for gone in ("Fake St", "Toronto", "1980-01-01", "fake rubies", "D000-FAKE", "000-00-0000"):
            self.assertNotIn(gone, text)
        self.assertEqual(c["data"]["Addresses"][0]["PairValue"],
                         {"AddressType": "H", "AddressState": "on", "AddressZip": "m5r2e3", "AddressCountry": "CA"})
        self.assertEqual((c["data"]["CustomerFirstName"], c["data"]["CustomerLastName"]), ("JANE", "DOE"))
        self.assertEqual(c["data"]["Emails"][0]["PairValue"], {"EmailEmail": "Jane.Doe@Example.com", "EmailSendPromo": True})
        self.assertEqual(c["ids"]["em"], [sha("jane.doe@example.com")])
        self.assertEqual(c["ids"]["ct"], [sha("toronto")])
        # the customer file is gone at once; the item file follows retention_days as before
        self.assertFalse(os.path.exists(os.path.join(env.inbox, "FullCustomerList.json")))
        self.assertFalse(os.path.exists(os.path.join(env.inbox, "completed", "FullCustomerList.json")))
        self.assertTrue(os.path.exists(os.path.join(env.inbox, "completed", "FullItemList.json")))
        # the same file sent again is recognised and removed too
        env.write("FullCustomerList.json", customers)
        eb.run_once(env.cfg)
        self.assertEqual(os.listdir(os.path.join(env.inbox, "completed")), ["FullItemList.json"])
        # the first sale still carries everything the destination needs
        self.assertEqual(self.sink.sales("001-S5001")[0]["customer"],
                         {"key": "001-1001", "first_name": "JANE", "last_name": "DOE",
                          "email": "Jane.Doe@Example.com", "phone": "416-555-0101"})

    def test_last_name_as_an_initial_from_the_start(self):
        env = self.env(last_name="initial")
        self.assertTrue(env.ingest())
        c = self.customer(env, "001-1001")
        self.assertEqual((c["data"]["CustomerLastName"], c["data"]["_edt"]), ("D.", {"level": 1, "last_name": "initial"}))
        self.assertEqual(c["ids"]["ln"], sha("doe"))
        sent = self.sink.sales("001-S5001")[0]["customer"]
        self.assertNotIn("last_name", sent)
        self.assertEqual((sent["last_initial"], sent["email"], sent["ids"]["ln"]), ("D.", "Jane.Doe@Example.com", sha("doe")))


class TestReducing(MinimiseCase):
    def test_reduced_only_after_the_destination_acknowledged_and_raw_days_passed(self):
        env = self.env()
        self.assertTrue(env.ingest())
        sent = len(self.sink.events)
        self.assertEqual(sent, 4)
        self.assertIsNotNone(self.customer(env, "001-1001")["sent_at"])
        self.assertIsNone(self.customer(env, "001-1005")["sent_at"])     # never on a sale
        eb.run_once(env.cfg)
        self.assertEqual(self.customer(env, "001-1001")["level"], 1)     # acknowledged today: not yet
        self.age(env)
        eb.run_once(env.cfg)
        c = self.customer(env, "001-1001")
        self.assertEqual(c["level"], 2)
        self.assertEqual(c["data"]["_edt"], {"level": 2, "last_name": "initial"})
        self.assertEqual((c["data"]["CustomerFirstName"], c["data"]["CustomerLastName"]), ("JANE", "D."))
        self.assertNotIn("CustomerCompany", c["data"])
        text = json.dumps(c["data"]).lower()
        for gone in ("doe", "example.com", "555"):
            self.assertNotIn(gone, text)
        self.assertEqual(c["data"]["Addresses"][0]["PairValue"]["AddressZip"], "m5r2e3")
        self.assertEqual(c["ids"]["ph_e164"], [sha("+14165550101")])
        # a customer no destination has received keeps email and phone
        other = self.customer(env, "001-1005")
        self.assertEqual((other["level"], other["data"]["Emails"][0]["PairValue"]["EmailEmail"]), (1, "jane.doe@example.com"))
        # the stored sale follows, and nothing is sent again
        db = env.db()
        stored = json.loads(db.execute("SELECT payload FROM sales WHERE sale_key='001-S5001'").fetchone()[0])
        db.close()
        self.assertEqual(stored["customer"], {"key": "001-1001", "first_name": "JANE", "last_initial": "D.",
                                              "minimal": True, "ids": c["ids"]})
        eb.run_once(env.cfg)
        self.assertEqual(len(self.sink.events), sent)

    def test_a_sale_from_transactions_for_a_minimal_customer_goes_out_marked_minimal(self):
        env = self.reduced()
        env.cfg["sales_from_transactions"] = True
        env.write("2-Transaction.json", {"TransactionLines": [
            {"SaleKey": "001-S7100", "LineType": "Item Sold", "Amount": 75, "ItemKey": "001-Z1",
             "SaleDate": "2026-12-01T10:00:00", "AssociateID": 0, "AssociateName": "", "CustomerKey": "001-1001",
             "ReferenceNo": "", "Description": "Fake Chain"}]})
        self.assertTrue(eb.run_once(env.cfg))
        c = self.sink.sales("001-S7100")[0]["customer"]
        self.assertTrue(c["minimal"])
        self.assertEqual((c["key"], c["first_name"], c["last_initial"]), ("001-1001", "JANE", "D."))
        for gone in ("last_name", "email", "phone"):
            self.assertNotIn(gone, c)

    def test_a_later_sale_for_a_minimal_customer_goes_out_marked_minimal(self):
        env = self.reduced()
        before = len(self.sink.events)
        env.write("2-ItemList.json", {"Items": [item("001-I900", S, "OM-100", status="S", sale={
            "key": "001-S7000", "date": "2026-12-01T10:00:00", "cust": "001-1001", "price": 4200, "tax": 546})]})
        self.assertTrue(eb.run_once(env.cfg))
        self.assertEqual(len(self.sink.events), before + 1)
        c = self.sink.sales("001-S7000")[0]["customer"]
        self.assertEqual((c["key"], c["first_name"], c["last_initial"], c["minimal"]), ("001-1001", "JANE", "D.", True))
        self.assertEqual(c["ids"]["em"], [sha("jane.doe@example.com")])
        for absent in ("last_name", "email", "phone"):
            self.assertNotIn(absent, c)

    def test_a_changed_sale_is_sent_again_and_an_unchanged_one_is_not(self):
        env = self.reduced()
        before = len(self.sink.events)
        # the piece changes location: the sale itself is the same, so nothing goes out
        env.write("2-ItemList.json", {"Items": [item("001-I012", S, "IW-300", vendor="IWC", status="S", ItemLocation="Safe", sale={
            "key": "001-S5001", "date": "2026-11-06T11:00:00", "cust": "001-1001", "price": 8000, "tax": 1040})]})
        eb.run_once(env.cfg)
        self.assertEqual(len(self.sink.events), before)
        # the price changes: the sale goes out again, still minimal
        env.write("3-ItemList.json", {"Items": [item("001-I012", S, "IW-300", vendor="IWC", status="S", ItemLocation="Safe", sale={
            "key": "001-S5001", "date": "2026-11-06T11:00:00", "cust": "001-1001", "price": 7500, "tax": 975})]})
        eb.run_once(env.cfg)
        again = self.sink.sales("001-S5001")[-1]
        self.assertEqual((len(self.sink.events), again["total"], again["customer"].get("minimal")), (before + 1, 7500, True))

    def test_a_sale_first_sent_without_its_customer_is_sent_again_when_the_customer_arrives(self):
        env = self.env()
        self.assertTrue(env.ingest())
        self.assertEqual(self.sink.sales("001-S5003")[0]["customer"], {"key": "001-9999"})
        env.write("2-CustomerList.json", [cust("001-9999", "Late", "Arrival", ["late@example.com"], ["416-555-0199"])])
        env.write("2-ItemList.json", {"Items": [item("001-I014", S, "OM-100", status="S", ItemLocation="Safe", sale={
            "key": "001-S5003", "date": "2026-11-08T13:00:00", "cust": "001-9999", "price": 700, "tax": 91})]})
        eb.run_once(env.cfg)
        self.assertEqual(self.sink.sales("001-S5003")[-1]["customer"]["email"], "late@example.com")

    def test_edge_sending_the_customer_again(self):
        env = self.reduced()
        # the same record: still minimal
        env.write("2-CustomerList.json", base_customers())
        eb.run_once(env.cfg)
        self.assertEqual(self.customer(env, "001-1001")["level"], 2)
        # a new email: kept in full again until a destination has heard it
        changed = base_customers()
        changed[1]["PairValue"]["Emails"][0]["PairValue"]["EmailEmail"] = "jane.new@example.com"
        env.write("3-CustomerList.json", changed)
        eb.run_once(env.cfg)
        c = self.customer(env, "001-1001")
        self.assertEqual((c["level"], c["sent_at"], c["data"]["CustomerLastName"]), (1, None, "DOE"))
        self.assertEqual(c["data"]["Emails"][0]["PairValue"]["EmailEmail"], "jane.new@example.com")
        self.assertNotIn("AddressStreet", c["data"]["Addresses"][0]["PairValue"])
        # a change that is not the email, phone or name: reduced again at the next pass
        changed[2]["PairValue"]["CustomerStoreId"] = 4
        env.write("4-CustomerList.json", changed)
        eb.run_once(env.cfg)
        self.assertEqual(self.customer(env, "001-1002")["level"], 2)

    def test_an_undelivered_sale_keeps_the_customer_in_full(self):
        env = self.env(idle_days=30)
        self.sink.status = 500
        self.assertFalse(env.ingest())
        self.assertIsNone(self.customer(env, "001-1001")["sent_at"])
        self.age(env, "UPDATE customers SET updated_at=?")
        self.age(env, "UPDATE outbox SET next_try=?", (9e12,))  # not due for another try yet
        eb.run_once(env.cfg)
        self.assertEqual(self.customer(env, "001-1001")["level"], 1)   # its sale is still waiting
        self.assertEqual(self.customer(env, "001-1005")["level"], 2)   # idle, and nothing waiting

    def test_idle_days_off_keeps_customers_no_destination_has_received(self):
        env = self.env()
        self.assertTrue(env.ingest())
        self.age(env, "UPDATE customers SET updated_at=?")
        eb.run_once(env.cfg)
        self.assertEqual(self.customer(env, "001-1005")["level"], 1)

    def test_delivered_events_do_not_outlive_raw_days(self):
        env = self.env(raw_days=3)
        self.assertTrue(env.ingest())
        db = env.db()
        four_days = (eb.datetime.now(eb.timezone.utc) - eb.timedelta(days=4)).isoformat(timespec="seconds")
        db.execute("UPDATE outbox SET sent_at=?", (four_days,))
        db.commit()
        eb.run_once(env.cfg)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0], 0)
        db.close()

    def test_turning_it_off_lets_edge_restore_the_full_record(self):
        env = self.reduced()
        off = dict(env.cfg, minimise={"enabled": False})
        env.write("9-CustomerList.json", base_customers() + [cust("001-1099", "New", "Person")])  # a fresh full export
        eb.run_once(off)
        c = self.customer(env, "001-1001")
        self.assertEqual((c["level"], c["ids"], c["data"]["CustomerLastName"]), (0, None, "DOE"))
        self.assertEqual(c["data"]["Addresses"][0]["PairValue"]["AddressStreet"], " 1  Fake St ")


class TestLookups(MinimiseCase):
    def test_interface_and_api_still_find_and_show_a_minimal_customer(self):
        env = self.reduced()
        db = env.ro_db()
        try:
            rows = eb.ui_query(db, env.cfg, "customers", {"q": "Jane.Doe@example.com"})["rows"]
            self.assertEqual(sorted(r["customer_key"] for r in rows), ["001-1001", "001-1005"])
            self.assertEqual([r["customer_key"] for r in eb.ui_query(db, env.cfg, "customers", {"q": "416 555 0101"})["rows"]],
                             ["001-1001"])
            # by whole last name: the minimal customer through the hash, the other through its email text
            self.assertEqual(sorted(r["customer_key"] for r in eb.ui_query(db, env.cfg, "customers", {"q": "doe"})["rows"]),
                             ["001-1001", "001-1005"])
            self.assertEqual([r["customer_key"] for r in eb.ui_query(db, env.cfg, "customers", {"q": "Smith"})["rows"]],
                             ["001-1002"])
            row = [r for r in rows if r["customer_key"] == "001-1001"][0]
            self.assertEqual((row["first_name"], row["last_name"], row["email"], row["phone"]), ("JANE", "D.", None, None))
            page = eb.ui_query(db, env.cfg, "customer", {"key": "001-1001"})
            self.assertEqual((page["customer"]["stored"], page["customer"]["emails"], page["extra"]),
                             ("minimal", [], [["Store id", 1]]))
            self.assertEqual(page["sales"][0]["customer"]["last_initial"], "D.")
            status, body = eb.api_query(db, env.cfg, {"customers"}, ["customers"], "email=JANE.DOE@example.com", 500)
            self.assertEqual((status, sorted(c["customer_key"] for c in body["data"])), (200, ["001-1001", "001-1005"]))
            minimal = [c for c in body["data"] if c["customer_key"] == "001-1001"][0]
            self.assertEqual((minimal["stored"], minimal["last_name"], minimal["emails"]), ("minimal", "D.", []))
            self.assertEqual(minimal["issues"], [])   # nothing to say "no contact" or compare by text
            other = [c for c in body["data"] if c["customer_key"] == "001-1005"][0]
            self.assertEqual([i["code"] for i in other["issues"]], ["duplicate_email"])   # still found, by hash
            status, body = eb.api_query(db, env.cfg, {"sales"}, ["sales", "001-S5001"], "", 500)
            self.assertEqual(body["data"]["customer"], {"key": "001-1001"})   # no customers scope: key only
        finally:
            db.close()


class TestOneOffCommand(MinimiseCase):
    def run_cmd(self, cfg, apply):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            eb.cmd_minimise(cfg, apply)
        return out.getvalue()

    def test_existing_rows_are_minimised_once(self):
        env = self.env(enabled=False)
        self.assertTrue(env.ingest())
        self.age(env)
        on = dict(env.cfg, minimise={"enabled": True})
        path = os.path.join(env.data, "edt.db")
        with open(path, "rb") as f:
            self.assertIn(b"Fake St", f.read())
        # without --yes: counts only
        said = self.run_cmd(on, False)
        self.assertIn("Would trim 6 customers", said)
        self.assertIn("holds 3 customers", said)
        self.assertIn("Nothing was changed", said)
        self.assertNotIn("Doe", said)
        self.assertEqual(self.customer(env, "001-1001")["level"], 0)
        self.assertTrue(os.path.exists(os.path.join(env.inbox, "completed", "FullCustomerList.json")))
        # with it
        said = self.run_cmd(on, True)
        self.assertIn("6 customers trimmed, 3 of them reduced", said)
        self.assertEqual([self.customer(env, k)["level"] for k in ("001-1001", "001-1002", "001-1004", "001-1005")],
                         [2, 2, 2, 1])
        self.assertFalse(os.path.exists(os.path.join(env.inbox, "completed", "FullCustomerList.json")))
        self.assertTrue(os.path.exists(os.path.join(env.inbox, "completed", "FullItemList.json")))
        db = env.db()
        stored = json.loads(db.execute("SELECT payload FROM sales WHERE sale_key='001-S5001'").fetchone()[0])
        self.assertTrue(stored["customer"]["minimal"])
        self.assertEqual(db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0], 4)   # sent today: kept for now
        db.close()
        db = env.db()
        kept = " ".join(r[0] for r in db.execute("SELECT data FROM customers WHERE level = 2 UNION ALL "
                                                 "SELECT payload FROM sales"))
        db.close()
        for gone in ("DOE", "Example.com", "example.com", "555-01", "smith"):
            self.assertNotIn(gone, kept)
        with open(path, "rb") as f:   # the file itself was rebuilt: no street or city left in unused pages
            raw = f.read()
        for gone in (b"Fake St", b"Toronto"):
            self.assertNotIn(gone, raw)
        # running it again changes nothing, and nothing was sent
        self.assertIn("0 customers trimmed, 0 of them reduced", self.run_cmd(on, True))
        self.assertEqual(len(self.sink.events), 4)

    def test_an_older_database_gains_the_columns_and_what_was_delivered(self):
        env = self.env(enabled=False)
        self.assertTrue(env.ingest())
        db = env.db()
        db.executescript("DROP INDEX customers_level; ALTER TABLE customers DROP COLUMN level; "
                         "ALTER TABLE customers DROP COLUMN ids; ALTER TABLE customers DROP COLUMN sent_at;")
        db.close()
        eb.open_db(env.cfg).close()
        self.assertIsNotNone(self.customer(env, "001-1001")["sent_at"])
        self.assertIsNone(self.customer(env, "001-1005")["sent_at"])
        self.assertEqual(self.customer(env, "001-1001")["level"], 0)


    def test_the_delivered_fill_finishes_after_a_stop_halfway(self):
        env = self.env(enabled=False)
        self.assertTrue(env.ingest())
        db = env.db()
        db.executescript("DROP INDEX customers_level; ALTER TABLE customers DROP COLUMN level; "
                         "ALTER TABLE customers DROP COLUMN ids; ALTER TABLE customers DROP COLUMN sent_at;")
        db.close()
        with mock.patch.object(eb, "mark_sent", side_effect=RuntimeError("stopped")):
            with self.assertRaises(RuntimeError):
                eb.open_db(env.cfg)
        self.assertIsNone(self.customer(env, "001-1001")["sent_at"])   # the columns are there, the fill is not
        eb.open_db(env.cfg).close()                                     # the next start does it
        self.assertIsNotNone(self.customer(env, "001-1001")["sent_at"])
        self.assertIsNone(self.customer(env, "001-1005")["sent_at"])

@unittest.skipUnless(_sqlcipher, "sqlcipher3 is not installed")
class TestWithAnEncryptedDatabase(MinimiseCase):
    def test_minimising_works_the_same_and_encrypt_checks_every_table(self):
        with mock.patch.dict(os.environ, {"EDT_TEST_DB_KEY": "cd" * 32}):
            plain = Env(tempfile.mkdtemp(dir=self._tmp.name), destinations=[self.sink.dest])
            self.assertTrue(plain.ingest())
            keyed = dict(plain.cfg, db_key_env="EDT_TEST_DB_KEY", minimise={"enabled": True})
            with contextlib.redirect_stdout(io.StringIO()):
                eb.cmd_encrypt(keyed)
            path = os.path.join(plain.data, "edt.db")
            with open(path, "rb") as f:
                self.assertNotIn(b"SQLite format 3", f.read(32))
            db = eb.connect_db(keyed)
            db.execute("UPDATE customers SET sent_at=? WHERE sent_at IS NOT NULL", (OLD,))
            db.commit()
            db.close()
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                eb.cmd_minimise(keyed, True)
            self.assertIn("6 customers trimmed, 3 of them reduced", out.getvalue())
            db = eb.connect_db(keyed, readonly=True)
            self.assertEqual([r[0] for r in db.execute("SELECT level FROM customers ORDER BY customer_key")],
                             [1, 2, 2, 2, 1, 1])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM transactions").fetchone()[0], 0)
            db.close()
            with self.assertRaises(sqlite3.DatabaseError):
                sqlite3.connect(path).execute("SELECT COUNT(*) FROM customers")


if __name__ == "__main__":
    unittest.main()

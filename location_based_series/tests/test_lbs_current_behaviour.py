"""Characterisation tests: how Location Based Series behaves today.

They pin the current naming, address/GSTIN fill, warehouse filtering and
field locks on all six document types (plus returns and debit notes), so that
later changes can prove Location mode is unchanged.

All data is made up. The company and parties are the India Compliance test
records; the Locations below are created by the tests themselves.

Run:
    bench --site <site> run-tests --app location_based_series \
        --module location_based_series.tests.test_lbs_current_behaviour
"""

import re

import frappe
from frappe.tests.utils import FrappeTestCase

COMPANY = "_Test Indian Registered Company"
ABBR = "_TIRC"
CUSTOMER = "_Test Registered Customer"
SUPPLIER = "_Test Registered Supplier"
ITEM = "_Test Trading Goods 1"
POSTING_DATE = "2026-12-10"
FY_CODE = "26"  # last two characters of "_Test Fiscal Year 2026"

ADDR_A = f"{COMPANY}-Billing"  # GSTIN 24...1ZC
ADDR_B = "_Test ISD Recipient KA-Billing"  # GSTIN 29...1Z2, another state
WH_A = f"Stores - {ABBR}"
WH_B = f"Finished Goods - {ABBR}"

LOC_A = "LBS Test Branch A"
LOC_B = "LBS Test Branch B"
LOC_NO_CODE = "LBS Test No Code"
LOC_NO_ADDRESS = "LBS Test No Address"
CODE_A = "LTA"
CODE_B = "LTB"

SALES = ("Sales Invoice", "Sales Order", "Delivery Note")
PURCHASE = ("Purchase Invoice", "Purchase Order", "Purchase Receipt")


def _ensure_location(name, code=None, address=None, warehouse=None):
	if not frappe.db.exists("Location", name):
		frappe.get_doc({"doctype": "Location", "location_name": name, "is_group": 0}).insert(
			ignore_permissions=True
		)
	frappe.db.set_value(
		"Location",
		name,
		{"lbs_location_code": code, "linked_address": address, "linked_warehouse": warehouse},
		update_modified=False,
	)


def _ensure_stock(warehouse, qty=50):
	"""Material Receipt so stock documents can be submitted."""
	from erpnext.stock.utils import get_stock_balance

	if get_stock_balance(ITEM, warehouse, POSTING_DATE) >= qty / 2:
		return
	se = frappe.get_doc(
		{
			"doctype": "Stock Entry",
			"stock_entry_type": "Material Receipt",
			"company": COMPANY,
			"posting_date": "2026-12-01",
			"set_posting_time": 1,
			"items": [
				{"item_code": ITEM, "qty": qty, "t_warehouse": warehouse, "basic_rate": 50, "conversion_factor": 1}
			],
		}
	)
	se.insert(ignore_permissions=True)
	se.submit()


def make_doc(doctype, location=LOC_A, save=True, **extra):
	"""Build (and by default insert) a minimal document of `doctype` at `location`."""
	item = {"item_code": ITEM, "qty": 1, "rate": 100, "conversion_factor": 1}
	doc = {"doctype": doctype, "company": COMPANY, "location": location, "currency": "INR"}

	if doctype in SALES:
		doc["customer"] = CUSTOMER
	else:
		doc["supplier"] = SUPPLIER

	if doctype in ("Sales Order", "Purchase Order"):
		doc["transaction_date"] = POSTING_DATE
		key = "delivery_date" if doctype == "Sales Order" else "schedule_date"
		doc[key] = POSTING_DATE
		item[key] = POSTING_DATE
	else:
		doc["posting_date"] = POSTING_DATE
		doc["set_posting_time"] = 1

	if doctype in ("Sales Invoice", "Purchase Invoice"):
		doc["due_date"] = POSTING_DATE
		doc["update_stock"] = 0
	if doctype == "Purchase Invoice":
		doc["bill_no"] = frappe.generate_hash(length=8)
		doc["bill_date"] = POSTING_DATE
	if doctype in ("Delivery Note", "Purchase Receipt", "Sales Order", "Purchase Order"):
		# Orders have no update_stock flag, so LBS checks their warehouses too.
		item["warehouse"] = WH_A if location == LOC_A else WH_B
	if doctype == "Purchase Receipt":
		item["received_qty"] = 1

	doc["items"] = [item]
	doc.update(extra)
	d = frappe.get_doc(doc)
	if save:
		d.insert(ignore_permissions=True)
	return d


def series_parts(name):
	"""Split an LBS name like 'SILTA26-0007' into ('SILTA26-', 7)."""
	m = re.match(r"^(.*-)(\d{4,})$", name)
	return (m.group(1), int(m.group(2))) if m else (name, None)


class LBSTestBase(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		_ensure_location(LOC_A, CODE_A, ADDR_A, WH_A)
		_ensure_location(LOC_B, CODE_B, ADDR_B, WH_B)
		_ensure_location(LOC_NO_CODE, None, ADDR_A, WH_A)
		_ensure_location(LOC_NO_ADDRESS, "LTN", None, WH_A)
		_ensure_stock(WH_A)
		_ensure_stock(WH_B)
		frappe.db.commit()

	def tearDown(self):
		frappe.db.rollback()


class TestNaming(LBSTestBase):
	"""Document numbers: prefix + location code + fiscal year code + counter."""

	EXPECTED_PREFIX = {
		"Sales Invoice": f"SI{CODE_A}{FY_CODE}-",
		"Purchase Invoice": f"PI{CODE_A}{FY_CODE}-",
		"Sales Order": f"SO{CODE_A}{FY_CODE}-",
		"Purchase Order": f"PO{CODE_A}{FY_CODE}-",
		"Delivery Note": f"DN{CODE_A}{FY_CODE}-",
		"Purchase Receipt": f"PR{CODE_A}{FY_CODE}-",
	}

	def test_series_per_doctype(self):
		for doctype, prefix in self.EXPECTED_PREFIX.items():
			with self.subTest(doctype=doctype):
				d = make_doc(doctype)
				self.assertEqual(series_parts(d.name)[0], prefix, d.name)
				self.assertEqual(d.lbs_location_code, CODE_A)
				self.assertEqual(d.lbs_doctype_code or "", "")

	def test_counter_continues(self):
		for doctype in self.EXPECTED_PREFIX:
			with self.subTest(doctype=doctype):
				first = make_doc(doctype)
				second = make_doc(doctype)
				p1, n1 = series_parts(first.name)
				p2, n2 = series_parts(second.name)
				self.assertEqual(p1, p2)
				self.assertEqual(n2, n1 + 1)

	def test_counter_is_per_location(self):
		a = make_doc("Sales Invoice", LOC_A)
		b = make_doc("Sales Invoice", LOC_B)
		self.assertEqual(series_parts(a.name)[0], f"SI{CODE_A}{FY_CODE}-")
		self.assertEqual(series_parts(b.name)[0], f"SI{CODE_B}{FY_CODE}-")

	def test_sales_invoice_return_and_debit_note(self):
		cn = make_doc("Sales Invoice", is_return=1, items=[{"item_code": ITEM, "qty": -1, "rate": 100}])
		self.assertEqual(series_parts(cn.name)[0], f"CDN{CODE_A}{FY_CODE}-")
		self.assertEqual(cn.lbs_doctype_code, "CR")

		dr = make_doc("Sales Invoice", is_debit_note=1)
		self.assertEqual(series_parts(dr.name)[0], f"SIDR{CODE_A}{FY_CODE}-")
		self.assertEqual(dr.lbs_doctype_code, "DR")

	def test_purchase_invoice_return(self):
		dbn = make_doc("Purchase Invoice", is_return=1, items=[{"item_code": ITEM, "qty": -1, "rate": 100}])
		self.assertEqual(series_parts(dbn.name)[0], f"DBN{CODE_A}{FY_CODE}-")
		self.assertEqual(dbn.lbs_doctype_code, "DR")

	def test_stock_returns(self):
		dn = make_doc("Delivery Note")
		dn.submit()
		from erpnext.stock.doctype.delivery_note.delivery_note import make_sales_return

		ret = make_sales_return(dn.name)
		ret.posting_date = POSTING_DATE
		ret.set_posting_time = 1
		ret.insert(ignore_permissions=True)
		self.assertEqual(ret.location, LOC_A)
		self.assertEqual(series_parts(ret.name)[0], f"DNSR{CODE_A}{FY_CODE}-")
		self.assertEqual(ret.lbs_doctype_code, "SR")

		pr = make_doc("Purchase Receipt")
		pr.submit()
		from erpnext.stock.doctype.purchase_receipt.purchase_receipt import make_purchase_return

		pret = make_purchase_return(pr.name)
		pret.posting_date = POSTING_DATE
		pret.set_posting_time = 1
		pret.insert(ignore_permissions=True)
		self.assertEqual(pret.location, LOC_A)
		self.assertEqual(series_parts(pret.name)[0], f"PRRR{CODE_A}{FY_CODE}-")
		self.assertEqual(pret.lbs_doctype_code, "RR")

	def test_invoice_return_from_original_keeps_location(self):
		si = make_doc("Sales Invoice")
		si.submit()
		from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return

		cn = make_sales_return(si.name)
		cn.posting_date = POSTING_DATE
		cn.set_posting_time = 1
		cn.insert(ignore_permissions=True)
		self.assertEqual(cn.location, LOC_A)
		self.assertEqual(series_parts(cn.name)[0], f"CDN{CODE_A}{FY_CODE}-")


class TestValidation(LBSTestBase):
	def test_location_required(self):
		for doctype in SALES + PURCHASE:
			with self.subTest(doctype=doctype):
				with self.assertRaisesRegex(frappe.ValidationError, "Select Location before Saving"):
					make_doc(doctype, location=None)

	def test_location_needs_code(self):
		with self.assertRaisesRegex(frappe.ValidationError, "Selected Location must have a Location Code."):
			make_doc("Sales Invoice", location=LOC_NO_CODE)

	def test_location_needs_address(self):
		with self.assertRaisesRegex(frappe.ValidationError, "Selected Location must have a Linked Address."):
			make_doc("Sales Invoice", location=LOC_NO_ADDRESS)

	def test_location_dimension_must_be_enabled(self):
		frappe.db.set_value("Accounting Dimension", {"document_type": "Location"}, "disabled", 1)
		with self.assertRaisesRegex(
			frappe.ValidationError,
			"Please enable 'Location' as an active Accounting Dimension before using it in transactions.",
		):
			make_doc("Sales Invoice")

	def test_sales_documents_take_company_address_and_gstin(self):
		gstin_b = frappe.db.get_value("Address", ADDR_B, "gstin")
		for doctype in SALES:
			with self.subTest(doctype=doctype):
				d = make_doc(doctype, location=LOC_B)
				self.assertEqual(d.company_address, ADDR_B)
				self.assertEqual(d.company_gstin, gstin_b)
				self.assertEqual(d.lbs_location_code, CODE_B)

	def test_purchase_documents_take_billing_address_and_gstin(self):
		gstin_b = frappe.db.get_value("Address", ADDR_B, "gstin")
		for doctype in PURCHASE:
			with self.subTest(doctype=doctype):
				d = make_doc(doctype, location=LOC_B)
				self.assertEqual(d.billing_address, ADDR_B)
				self.assertEqual(d.company_gstin, gstin_b)
				self.assertEqual(d.lbs_location_code, CODE_B)
				self.assertTrue((d.place_of_supply or "").startswith("29"), d.place_of_supply)

	def test_location_locked_after_first_save(self):
		for doctype in SALES + PURCHASE:
			with self.subTest(doctype=doctype):
				d = make_doc(doctype, location=LOC_A)
				d.location = LOC_B
				with self.assertRaises(frappe.ValidationError):
					d.save()

	def test_company_address_reset_from_location_on_save(self):
		"""The address 'lock' never fires today: validation first resets the
		address from the Location, so a manual change is silently overwritten."""
		d = make_doc("Sales Invoice", location=LOC_A)
		d.company_address = ADDR_B
		d.save()
		self.assertEqual(d.company_address, ADDR_A)

		p = make_doc("Purchase Invoice", location=LOC_A)
		p.billing_address = ADDR_B
		p.save()
		self.assertEqual(p.billing_address, ADDR_A)

	def test_item_and_tax_rows_location_today(self):
		"""LBS sets only the header. A server-side insert leaves item rows blank
		(the desk form copies the header there); GL rows still get the header
		value because ERPNext falls back to it (see TestLedger)."""
		d = make_doc("Sales Invoice", location=LOC_A)
		self.assertEqual(d.location, LOC_A)
		self.assertEqual([r.get("location") for r in d.items], [None] * len(d.items))


class TestWarehouses(LBSTestBase):
	def test_stock_document_warehouse_must_belong_to_location(self):
		with self.assertRaisesRegex(frappe.ValidationError, "is not valid for location"):
			make_doc("Delivery Note", location=LOC_A, items=[{"item_code": ITEM, "qty": 1, "rate": 100, "warehouse": WH_B}])

	def test_order_warehouse_is_checked_too(self):
		for doctype in ("Sales Order", "Purchase Order"):
			with self.subTest(doctype=doctype):
				key = "delivery_date" if doctype == "Sales Order" else "schedule_date"
				with self.assertRaisesRegex(frappe.ValidationError, "is not valid for location"):
					make_doc(
						doctype,
						location=LOC_A,
						items=[{"item_code": ITEM, "qty": 1, "rate": 100, "warehouse": WH_B, key: POSTING_DATE}],
					)

	def test_single_warehouse_is_auto_filled(self):
		d = make_doc("Delivery Note", location=LOC_A, items=[{"item_code": ITEM, "qty": 1, "rate": 100}])
		self.assertEqual(d.items[0].warehouse, WH_A)

	def test_invoice_without_update_stock_skips_warehouse_check(self):
		d = make_doc(
			"Sales Invoice",
			location=LOC_A,
			update_stock=0,
			items=[{"item_code": ITEM, "qty": 1, "rate": 100, "warehouse": WH_B}],
		)
		self.assertEqual(d.items[0].warehouse, WH_B)

	def test_dispatch_location_drives_warehouse(self):
		d = make_doc(
			"Delivery Note",
			location=LOC_A,
			dispatch_location=LOC_B,
			items=[{"item_code": ITEM, "qty": 1, "rate": 100, "warehouse": WH_B}],
		)
		self.assertEqual(d.company_address, ADDR_A)
		self.assertEqual(d.dispatch_address_name, ADDR_B)

	def test_shipping_location_drives_warehouse(self):
		d = make_doc(
			"Purchase Receipt",
			location=LOC_A,
			shipping_location=LOC_B,
			items=[{"item_code": ITEM, "qty": 1, "rate": 100, "warehouse": WH_B, "received_qty": 1}],
		)
		self.assertEqual(d.billing_address, ADDR_A)
		self.assertEqual(d.shipping_address, ADDR_B)


class TestLedger(LBSTestBase):
	"""Snapshot of which ledger rows carry the Location today."""

	def _gl(self, voucher_type, voucher_no):
		return frappe.get_all(
			"GL Entry",
			filters={"voucher_type": voucher_type, "voucher_no": voucher_no, "is_cancelled": 0},
			fields=["account", "debit", "credit", "location", "cost_center"],
			order_by="account",
		)

	def test_sales_invoice_gl_rows_carry_location(self):
		si = make_doc("Sales Invoice", location=LOC_A)
		si.submit()
		rows = self._gl("Sales Invoice", si.name)
		self.assertTrue(rows)
		self.assertEqual({r.location for r in rows}, {LOC_A}, rows)

	def test_purchase_invoice_gl_rows_carry_location(self):
		pi = make_doc("Purchase Invoice", location=LOC_A)
		pi.submit()
		rows = self._gl("Purchase Invoice", pi.name)
		self.assertTrue(rows)
		self.assertEqual({r.location for r in rows}, {LOC_A}, rows)

	def test_cancel_keeps_location_on_reversal(self):
		si = make_doc("Sales Invoice", location=LOC_A)
		si.submit()
		si.cancel()
		rows = frappe.get_all(
			"GL Entry",
			filters={"voucher_type": "Sales Invoice", "voucher_no": si.name},
			fields=["location", "is_cancelled"],
		)
		self.assertTrue(rows)
		self.assertEqual({r.location for r in rows}, {LOC_A}, rows)

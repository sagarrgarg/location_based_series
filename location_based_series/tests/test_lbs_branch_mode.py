"""Location Based Series in Cost Center branch mode (BNS setting).

Needs Business Needed Solutions for the mode; skipped without it. Made-up data.

Run:
    bench --site <site> run-tests --app location_based_series \
        --module location_based_series.tests.test_lbs_branch_mode
"""

import unittest
from unittest.mock import patch

import frappe

from location_based_series import branch_compat
from location_based_series.tests.test_lbs_current_behaviour import (
	ABBR,
	ADDR_A,
	ADDR_B,
	CODE_A,
	CODE_B,
	COMPANY,
	FY_CODE,
	ITEM,
	LOC_A,
	LOC_B,
	POSTING_DATE,
	PURCHASE,
	SALES,
	WH_A,
	WH_B,
	LBSTestBase,
	make_doc,
	series_parts,
)

ROOT_CC = f"{COMPANY} - {ABBR}"
CC_A = f"LBS Branch A - {ABBR}"
CC_B = f"LBS Branch B - {ABBR}"
CC_NO_CODE = f"LBS Branch No Code - {ABBR}"
TAX_ACCOUNT = f"Freight and Forwarding Charges - {ABBR}"


def _ensure_cc(name, code, mirror, address, warehouse):
	if not frappe.db.exists("Cost Center", name):
		frappe.get_doc(
			{
				"doctype": "Cost Center",
				"cost_center_name": name.rsplit(" - ", 1)[0],
				"parent_cost_center": ROOT_CC,
				"company": COMPANY,
				"is_group": 0,
			}
		).insert(ignore_permissions=True)
	frappe.db.set_value(
		"Cost Center",
		name,
		{"branch_code": code, "mirror_location": mirror, "linked_address": address, "linked_warehouse": warehouse},
		update_modified=False,
	)


def set_mode(mode):
	api = branch_compat.get_branch_api()
	frappe.db.set_single_value(api.SETTINGS, "branch_dimension", mode)
	api.clear_branch_cache()


def make_cc_doc(doctype, branch=CC_A, **extra):
	"""A document in Cost Center mode: the branch is the cost centre, no Location."""
	return make_doc(doctype, location=None, cost_center=branch, **extra)


def _with_wh(doctype, branch_wh):
	"""make_doc picks warehouses by Location; in Cost Center mode pass them explicitly."""
	key = {"Sales Order": "delivery_date", "Purchase Order": "schedule_date"}.get(doctype)
	item = {"item_code": ITEM, "qty": 1, "rate": 100, "warehouse": branch_wh}
	if key:
		item[key] = POSTING_DATE
	if doctype == "Purchase Receipt":
		item["received_qty"] = 1
	return [item]


class BranchModeBase(LBSTestBase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		if not branch_compat.get_branch_api():
			raise unittest.SkipTest("Business Needed Solutions is not installed")
		_ensure_cc(CC_A, CODE_A, LOC_A, ADDR_A, WH_A)
		_ensure_cc(CC_B, CODE_B, LOC_B, ADDR_B, WH_B)
		_ensure_cc(CC_NO_CODE, None, None, ADDR_A, WH_A)
		frappe.db.commit()

	def setUp(self):
		set_mode("Cost Center")

	def tearDown(self):
		frappe.db.rollback()
		branch_compat.get_branch_api().clear_branch_cache()


class TestCostCenterNaming(BranchModeBase):
	PREFIX = {
		"Sales Invoice": "SI",
		"Purchase Invoice": "PI",
		"Sales Order": "SO",
		"Purchase Order": "PO",
		"Delivery Note": "DN",
		"Purchase Receipt": "PR",
	}

	def test_same_series_per_doctype(self):
		for doctype, prefix in self.PREFIX.items():
			with self.subTest(doctype=doctype):
				d = make_cc_doc(doctype, items=_with_wh(doctype, WH_A))
				self.assertEqual(series_parts(d.name)[0], f"{prefix}{CODE_A}{FY_CODE}-", d.name)
				self.assertEqual(d.lbs_location_code, CODE_A)

	def test_counter_continues_across_the_switch(self):
		for doctype in self.PREFIX:
			with self.subTest(doctype=doctype):
				set_mode("Location")
				before = make_doc(doctype)
				set_mode("Cost Center")
				after = make_cc_doc(doctype, items=_with_wh(doctype, WH_A))
				p1, n1 = series_parts(before.name)
				p2, n2 = series_parts(after.name)
				self.assertEqual(p1, p2)
				self.assertEqual(n2, n1 + 1)

	def test_returns_and_debit_note(self):
		cn = make_cc_doc("Sales Invoice", is_return=1, items=[{"item_code": ITEM, "qty": -1, "rate": 100}])
		self.assertEqual(series_parts(cn.name)[0], f"CDN{CODE_A}{FY_CODE}-")
		dr = make_cc_doc("Sales Invoice", is_debit_note=1)
		self.assertEqual(series_parts(dr.name)[0], f"SIDR{CODE_A}{FY_CODE}-")
		dbn = make_cc_doc("Purchase Invoice", is_return=1, items=[{"item_code": ITEM, "qty": -1, "rate": 100}])
		self.assertEqual(series_parts(dbn.name)[0], f"DBN{CODE_A}{FY_CODE}-")


class TestCostCenterValidation(BranchModeBase):
	def test_branch_required(self):
		default_cc = frappe.get_cached_value("Company", COMPANY, "cost_center")
		for doctype in SALES + PURCHASE:
			with self.subTest(doctype=doctype):
				with self.assertRaisesRegex(frappe.ValidationError, "Select Branch before Saving"):
					make_cc_doc(doctype, branch=default_cc, items=_with_wh(doctype, WH_A))

	def test_branch_needs_code(self):
		with self.assertRaisesRegex(frappe.ValidationError, "Selected Branch must have a Branch Code."):
			make_cc_doc("Sales Invoice", branch=CC_NO_CODE)

	def test_mirror_location_and_addresses(self):
		gstin_b = frappe.db.get_value("Address", ADDR_B, "gstin")
		for doctype in SALES + PURCHASE:
			with self.subTest(doctype=doctype):
				d = make_cc_doc(doctype, branch=CC_B, items=_with_wh(doctype, WH_B))
				self.assertEqual(d.cost_center, CC_B)
				self.assertEqual(d.location, LOC_B)
				self.assertEqual(d.lbs_location_code, CODE_B)
				self.assertEqual(d.company_gstin, gstin_b)
				address = d.billing_address if doctype in PURCHASE else d.company_address
				self.assertEqual(address, ADDR_B)

	def test_branch_taken_from_location_when_only_location_given(self):
		d = make_doc("Sales Invoice", location=LOC_B)
		self.assertEqual(d.cost_center, CC_B)
		self.assertEqual(series_parts(d.name)[0], f"SI{CODE_B}{FY_CODE}-")

	def test_items_and_taxes_carry_branch(self):
		d = make_cc_doc(
			"Sales Invoice",
			taxes=[{"charge_type": "Actual", "account_head": TAX_ACCOUNT, "description": "Freight", "tax_amount": 10}],
		)
		self.assertEqual({r.cost_center for r in d.items}, {CC_A})
		self.assertEqual({r.location for r in d.items}, {LOC_A})
		self.assertEqual({r.cost_center for r in d.taxes}, {CC_A})

	def test_branch_locked_after_first_save(self):
		d = make_cc_doc("Sales Invoice")
		d.cost_center = CC_B
		with self.assertRaisesRegex(frappe.ValidationError, "cannot be changed after saving"):
			d.save()

	def test_location_dimension_not_required(self):
		frappe.db.set_value("Accounting Dimension", {"document_type": "Location"}, "disabled", 1)
		d = make_cc_doc("Sales Invoice")
		self.assertEqual(d.cost_center, CC_A)

	def test_warehouse_must_belong_to_branch(self):
		with self.assertRaisesRegex(frappe.ValidationError, "is not valid for branch"):
			make_cc_doc("Delivery Note", items=_with_wh("Delivery Note", WH_B))

	def test_dispatch_branch(self):
		d = make_cc_doc("Delivery Note", dispatch_branch=CC_B, items=_with_wh("Delivery Note", WH_B))
		self.assertEqual(d.dispatch_location, LOC_B)
		self.assertEqual(d.dispatch_address_name, ADDR_B)
		self.assertEqual(d.company_address, ADDR_A)

	def test_shipping_branch(self):
		d = make_cc_doc("Purchase Receipt", shipping_branch=CC_B, items=_with_wh("Purchase Receipt", WH_B))
		self.assertEqual(d.shipping_location, LOC_B)
		self.assertEqual(d.shipping_address, ADDR_B)
		self.assertEqual(d.billing_address, ADDR_A)

	def test_without_bns_location_mode_is_used(self):
		apps = [a for a in frappe.get_installed_apps() if a != "business_needed_solutions"]
		with patch("frappe.get_installed_apps", return_value=apps):
			self.assertIsNone(branch_compat.get_branch_api())
		# BNS's own hooks still load on this site, so simulate its absence at
		# the LBS boundary only: LBS must fall back to the Location path.
		with patch.object(branch_compat, "get_branch_api", return_value=None):
			with self.assertRaisesRegex(frappe.ValidationError, "Select Location before Saving"):
				make_cc_doc("Sales Invoice")


class TestCostCenterLedger(BranchModeBase):
	def _gl(self, voucher_type, voucher_no, **filters):
		return frappe.get_all(
			"GL Entry",
			filters={"voucher_type": voucher_type, "voucher_no": voucher_no, **filters},
			fields=["account", "cost_center", "location", "is_cancelled"],
		)

	def test_invoice_ledger_rows_carry_branch(self):
		for doctype in ("Sales Invoice", "Purchase Invoice"):
			with self.subTest(doctype=doctype):
				d = make_cc_doc(doctype, branch=CC_B, items=_with_wh(doctype, WH_B))
				d.submit()
				rows = self._gl(doctype, d.name, is_cancelled=0)
				self.assertTrue(rows)
				self.assertEqual({r.cost_center for r in rows}, {CC_B}, rows)
				self.assertEqual({r.location for r in rows}, {LOC_B}, rows)

	def test_stock_document_ledger_rows_carry_branch(self):
		for doctype in ("Delivery Note", "Purchase Receipt"):
			with self.subTest(doctype=doctype):
				d = make_cc_doc(doctype, items=_with_wh(doctype, WH_A))
				d.submit()
				rows = self._gl(doctype, d.name, is_cancelled=0)
				if rows:  # perpetual inventory off -> no GL
					self.assertEqual({r.cost_center for r in rows}, {CC_A}, rows)
					self.assertEqual({r.location for r in rows}, {LOC_A}, rows)

	def test_cancel_keeps_branch(self):
		d = make_cc_doc("Sales Invoice")
		d.submit()
		d.cancel()
		rows = self._gl("Sales Invoice", d.name)
		self.assertTrue(rows)
		self.assertEqual({r.cost_center for r in rows}, {CC_A})
		self.assertEqual({r.location for r in rows}, {LOC_A})

	def test_return_keeps_branch(self):
		d = make_cc_doc("Sales Invoice")
		d.submit()
		from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return

		cn = make_sales_return(d.name)
		cn.insert(ignore_permissions=True)
		self.assertEqual(cn.cost_center, CC_A)
		self.assertEqual(series_parts(cn.name)[0], f"CDN{CODE_A}{FY_CODE}-")


class TestDoctypeScriptsJoinSafely(BranchModeBase):
	"""Frappe joins every app's doctype_js for a form into one script. A file whose
	first statement starts with "(" or "[" would be read as a call on the previous
	app's last expression (e.g. a frappe.ui.form.on(...) with no semicolon), and
	the whole form fails to load."""

	def test_no_script_starts_with_a_bracket(self):
		import os

		hooks = frappe.get_hooks("doctype_js", app_name="location_based_series")
		files = {f for paths in hooks.values() for f in (paths if isinstance(paths, list) else [paths])}
		for rel in sorted(files):
			path = frappe.get_app_path("location_based_series", rel)
			if not os.path.exists(path):
				continue
			with open(path) as fh:
				code = [
					line.strip() for line in fh if line.strip() and not line.strip().startswith(("//", "/*", "*"))
				]
			if code:
				self.assertFalse(code[0].startswith(("(", "[", "`")), f"{rel} starts with {code[0][:20]!r}")

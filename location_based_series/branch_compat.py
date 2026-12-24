"""Branch mode support for Location Based Series.

The branch dimension (Location or Cost Center) is chosen in Business Needed
Solutions (BNS Branch Accounting Settings). LBS asks BNS only when BNS is
installed; without it, LBS always works on Location exactly as before.

Cost Center mode:
- the branch is a leaf Cost Center (`cost_center`) carrying `branch_code`,
  `linked_address`, `linked_warehouse` and `mirror_location`;
- `location` is still written, from the mirror, so Location-based reports work;
- document numbers keep the same series because a branch's code equals its
  mirror Location's code.
"""

import frappe
from frappe import _
from frappe.contacts.doctype.address.address import get_address_display
from frappe.utils.nestedset import get_descendants_of

PURCHASE_DOCTYPES = ("Purchase Invoice", "Purchase Receipt", "Purchase Order")


def get_branch_api():
	"""BNS branch module, or None when BNS is not installed."""
	if "business_needed_solutions" not in frappe.get_installed_apps():
		return None
	try:
		from business_needed_solutions.bns_branch_accounting import branch
	except ImportError:
		return None
	return branch


def is_cost_center_mode():
	api = get_branch_api()
	return bool(api and api.is_cost_center_mode())


# ---------------------------------------------------------------------------
# Naming
# ---------------------------------------------------------------------------


def resolve_branch(doc):
	"""Cost Center mode: the document's branch cost centre.

	Uses `cost_center` unless it is blank or the company default; then the
	Cost Center mirroring `location`; then, for POS invoices, the POS Profile's
	cost centre.
	"""
	api = get_branch_api()
	company = doc.get("company")
	value = doc.get("cost_center")
	if not api.is_unallocated(value, company):
		return value
	from_location = api.get_branch_for_location(doc.get("location"))
	if from_location:
		return from_location
	if doc.get("is_pos") and doc.get("pos_profile"):
		pos_cc = frappe.db.get_value("POS Profile", doc.pos_profile, "cost_center")
		if not api.is_unallocated(pos_cc, company):
			return pos_cc
	return None


def get_lbs_code(doc):
	"""The code used in the document number (before validate runs)."""
	if is_cost_center_mode():
		branch = resolve_branch(doc)
		if branch:
			code = get_branch_api().get_branch_details(branch).code
			if code:
				return code
	return doc.lbs_location_code


# ---------------------------------------------------------------------------
# Validation, Cost Center mode
# ---------------------------------------------------------------------------


def warehouses_under(linked_warehouse):
	"""Enabled leaf warehouses at or under `linked_warehouse`."""
	if not linked_warehouse:
		return []
	info = frappe.db.get_value("Warehouse", linked_warehouse, ["is_group", "disabled"], as_dict=True)
	if not info:
		return []
	if not info.is_group:
		return [] if info.disabled else [linked_warehouse]
	descendants = get_descendants_of("Warehouse", linked_warehouse, ignore_permissions=True)
	if not descendants:
		return []
	return frappe.get_all(
		"Warehouse", filters={"name": ["in", descendants], "is_group": 0, "disabled": 0}, pluck="name"
	)


def branch_warehouses(details):
	"""Warehouses valid for a branch: its own linked warehouse, else its mirror Location's."""
	linked = details.warehouse
	if not linked and details.mirror and frappe.get_meta("Location").has_field("linked_warehouse"):
		linked = frappe.db.get_value("Location", details.mirror, "linked_warehouse")
	return warehouses_under(linked)


def validate_doc_cost_center(doc):
	from location_based_series.events.validation import (
		_is_non_stock_item,
		_should_skip_warehouse_validation,
		auto_set_child_table_warehouses,
	)
	from location_based_series.utils import set_place_of_supply_for_purchase_doc

	api = get_branch_api()

	# STEP 1: the branch
	branch = resolve_branch(doc)
	if not branch:
		frappe.throw(_("Select Branch before Saving"))
	details = api.get_branch_details(branch)
	if not details.code:
		frappe.throw(_("Selected Branch must have a Branch Code."))
	if not details.address:
		frappe.throw(_("Selected Branch must have a Linked Address."))

	# STEP 2: header, item and tax rows carry the branch; Location mirrors it
	doc.cost_center = branch
	if details.mirror and doc.meta.has_field("location"):
		doc.location = details.mirror
	api.set_branch(doc, branch)
	doc.lbs_location_code = details.code

	if doc.doctype in PURCHASE_DOCTYPES:
		doc.billing_address = details.address
		doc.billing_address_display = get_address_display(details.address)
		if details.gstin:
			doc.company_gstin = details.gstin
		if doc.get("shipping_address") == details.address:
			doc.shipping_address = ""
			doc.shipping_address_display = ""
	else:
		doc.company_address = details.address
		doc.company_address_display = get_address_display(details.address)
		if details.gstin:
			doc.company_gstin = details.gstin

	# STEP 3: dispatch / shipping branch
	driving = details
	for branch_field, location_field, address_field, label in (
		("dispatch_branch", "dispatch_location", "dispatch_address_name", _("Dispatch Branch")),
		("shipping_branch", "shipping_location", "shipping_address", _("Shipping Branch")),
	):
		value = doc.get(branch_field) if doc.meta.has_field(branch_field) else None
		if not value:
			continue
		other = api.get_branch_details(value)
		if not other.address:
			frappe.throw(_("Selected {0} must have a Linked Address.").format(label))
		if not branch_warehouses(other):
			frappe.throw(_("Selected {0} must have a Linked Warehouse.").format(label))
		if other.mirror and doc.meta.has_field(location_field):
			doc.set(location_field, other.mirror)
		if doc.meta.has_field(address_field) and not doc.get(address_field):
			doc.set(address_field, other.address)
			if address_field == "dispatch_address_name":
				doc.dispatch_address = get_address_display(other.address)
			else:
				doc.shipping_address_display = get_address_display(other.address)
		if driving is details:
			driving = other  # dispatch wins over shipping, as in Location mode

	# STEP 4: warehouses
	valid = branch_warehouses(driving)
	if driving is details and not valid:
		frappe.throw(
			_("No valid warehouses found for branch '{0}'. Please ensure the branch has a linked warehouse.").format(
				branch
			)
		)
	if valid:
		if len(valid) == 1:
			for field in ("warehouse", "set_warehouse", "source_warehouse"):
				if doc.meta.has_field(field) and not doc.get(field):
					doc.set(field, valid[0])
			auto_set_child_table_warehouses(doc, valid[0], valid)
		if not _should_skip_warehouse_validation(doc):
			_validate_warehouses(doc, valid, _is_non_stock_item)

	# STEP 5: place of supply (purchase)
	set_place_of_supply_for_purchase_doc(doc)

	# STEP 6: lock after the first save
	if not doc.is_new():
		old = frappe.get_doc(doc.doctype, doc.name)
		old_branch = old.get("cost_center")
		if not api.is_unallocated(old_branch, doc.company) and old_branch != doc.cost_center:
			frappe.throw(_("Field '{0}' cannot be changed after saving.").format("cost_center"))
		if doc.docstatus != 0:
			for field in ("dispatch_branch", "shipping_branch"):
				if doc.meta.has_field(field) and doc.get(field) != old.get(field):
					frappe.throw(_("Field '{0}' cannot be changed after document is submitted.").format(field))
		for field in ("is_return", "is_rate_adjustment"):
			if doc.meta.has_field(field) and doc.get(field) != old.get(field):
				frappe.throw(_("Field '{0}' cannot be changed after saving.").format(field))


def _validate_warehouses(doc, valid, is_non_stock_item):
	for field in ("warehouse", "set_warehouse", "source_warehouse"):
		value = doc.get(field) if doc.meta.has_field(field) else None
		if value and value not in valid:
			frappe.throw(
				_("Warehouse '{0}' in field '{1}' is not valid for branch '{2}'. Valid warehouses are: {3}").format(
					value, field, doc.cost_center, ", ".join(valid)
				)
			)
	for table in ("items", "item_details", "stock_entries"):
		if not doc.meta.has_field(table):
			continue
		for idx, row in enumerate(doc.get(table) or [], start=1):
			if is_non_stock_item(row):
				continue
			for field in ("warehouse", "s_warehouse", "t_warehouse", "source_warehouse"):
				value = row.get(field)
				if value and value not in valid:
					frappe.throw(
						_(
							"Warehouse '{0}' in row {1}, field '{2}' is not valid for branch '{3}'. Valid warehouses are: {4}"
						).format(value, idx, field, doc.cost_center, ", ".join(valid))
					)

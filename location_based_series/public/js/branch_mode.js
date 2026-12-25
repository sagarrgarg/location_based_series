// Cost Center branch mode (chosen in BNS Branch Accounting Settings).
// In Location mode, or without BNS, this file does nothing.
//
// Cost Center mode: the form shows one field labelled "Branch" (cost_center),
// filtered by company and leaf only, and hides Location. The branch's mirror
// Location is written into the hidden location fields so the existing
// location-based warehouse filters keep working.

;(function () {
    const BRANCH_DOCTYPES = [
        'Sales Invoice', 'Purchase Invoice', 'Sales Order',
        'Purchase Order', 'Delivery Note', 'Purchase Receipt'
    ];
    const PAIRS = [
        ['cost_center', 'location', 'main'],
        ['dispatch_branch', 'dispatch_location', 'dispatch'],
        ['shipping_branch', 'shipping_location', 'shipping']
    ];

    function isCostCenterMode() {
        return (frappe.boot && frappe.boot.bns_branch_mode) === 'Cost Center';
    }

    function branchQuery(frm) {
        return { filters: { company: frm.doc.company, is_group: 0, disabled: 0 } };
    }

    function applyBranchMode(frm) {
        if (!isCostCenterMode()) return;
        PAIRS.forEach(([branchField, locationField]) => {
            if (frm.fields_dict[locationField]) {
                frm.set_df_property(locationField, 'hidden', 1);
            }
            if (frm.fields_dict[branchField]) {
                frm.set_query(branchField, () => branchQuery(frm));
            }
        });
        if (frm.fields_dict.cost_center) {
            frm.set_df_property('cost_center', 'label', __('Branch'));
            frm.set_df_property('cost_center', 'reqd', 1);
        }
    }

    function syncMirror(frm, branchField, locationField, locationType) {
        if (!isCostCenterMode() || !frm.fields_dict[locationField]) return;
        const value = frm.doc[branchField];
        if (!value) return;
        frappe.db.get_value('Cost Center', value, 'mirror_location').then((r) => {
            const mirror = r && r.message && r.message.mirror_location;
            if (!mirror || frm.doc[locationField] === mirror) return;
            frm.set_value(locationField, mirror).then(() => {
                if (window.locationUtils) {
                    if (locationType === 'main') {
                        window.locationUtils.setLocationQueries(frm, 'main', locationField);
                    } else {
                        window.locationUtils.handleLocationChange(frm, locationType, locationField);
                    }
                }
            });
        });
    }

    BRANCH_DOCTYPES.forEach((doctype) => {
        const handlers = {
            onload: applyBranchMode,
            refresh: applyBranchMode,
            company: applyBranchMode
        };
        PAIRS.forEach(([branchField, locationField, locationType]) => {
            handlers[branchField] = (frm) => syncMirror(frm, branchField, locationField, locationType);
        });
        frappe.ui.form.on(doctype, handlers);
    });
})();

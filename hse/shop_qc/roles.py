# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""Shop QC role names (QM-165 Appendix A.1).

The Production Manager role is the module role for the QM-165 §2.2 Production Manager position
(back of house). The Operations Manager role is the §2.3 Operations Manager position (front of
house), with the same Shop QC rights; it enters the Operations authorization on NCRs raised
outside production. ERPNext's Manufacturing Manager keeps those rights for existing users, but
PSIF does not assign it.
"""

PRODUCTION_MANAGER = "Production Manager"
OPERATIONS_MANAGER = "Operations Manager"
MANUFACTURING_MANAGER = "Manufacturing Manager"
OPERATIONS_ROLES = (PRODUCTION_MANAGER, OPERATIONS_MANAGER, MANUFACTURING_MANAGER)
# QM-165 Section 2.1 / A.1: the Quality Manager position (the Production Manager holds this role
# while acting as alternate). System Manager is the administrator's way in.
QUALITY_MANAGER = "Quality Manager"
QUALITY_ROLES = (QUALITY_MANAGER, "System Manager")
# QM-165 4.5.3: who may cancel a Rejected inspection (it also cancels the Rework or NCR).
CANCEL_REJECTED_ROLES = (QUALITY_MANAGER, *OPERATIONS_ROLES, "System Manager")
# QM-165 4.2.11: who may submit an inspection with another person as Inspected By (with a reason).
ENTER_FOR_OTHERS_ROLES = (QUALITY_MANAGER, PRODUCTION_MANAGER, "System Manager")
# QM-165 4.13.3: the Design team signs off design changes that affect pressure rating or safety.
DESIGN_TEAM = "Design Team"
# MAN-103 4.5: approves change orders over the Territory Manager's limit or rated high risk.
SENIOR_MANAGEMENT = "Senior Management"

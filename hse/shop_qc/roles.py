# Copyright (c) 2026, Calvin Johnston and contributors
# For license information, please see license.txt
"""Shop QC role names (QM-165 Appendix A.1).

The Production Manager role is the module role for the QM-165 §2.2 Production Manager position.
ERPNext's Manufacturing Manager keeps the same Shop QC rights, so Operations staff who hold it
(for example, on NCRs raised outside production) can still act.
"""

PRODUCTION_MANAGER = "Production Manager"
MANUFACTURING_MANAGER = "Manufacturing Manager"
OPERATIONS_ROLES = (PRODUCTION_MANAGER, MANUFACTURING_MANAGER)
# QM-165 Section 2.1 / A.1: the Quality Manager position (the Production Manager holds this role
# while acting as alternate). System Manager is the administrator's way in.
QUALITY_MANAGER = "Quality Manager"
QUALITY_ROLES = (QUALITY_MANAGER, "System Manager")
# QM-165 4.5.3: who may cancel a Rejected inspection (it also cancels the Rework or NCR).
CANCEL_REJECTED_ROLES = (QUALITY_MANAGER, *OPERATIONS_ROLES, "System Manager")
# QM-165 4.13.3: the Design team signs off design changes that affect pressure rating or safety.
DESIGN_TEAM = "Design Team"

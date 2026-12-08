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

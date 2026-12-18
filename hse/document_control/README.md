# Document Control (QM-005)

The **Controlled Document** register replaces the Smartsheet Controlled Documents List
(QM-005 §4.3.2): one record per controlled document, named by its number (QM-165, SAF-800, ...),
with title, type, internal or external origin, process area, status, process owner, location of
the controlled copy and periodic review dates.

## Status

| Status | Meaning |
| --- | --- |
| Not Started, Draft, In Review | Being written or reviewed. Set by hand. |
| Issued | Released for use. Set only by submitting a Document Revision (or by the Smartsheet import). |
| Obsolete | No longer authorized for use (QM-005 §3.3). Obsolete date, Superseded By and a reason. No new revisions until it is reinstated. |

## Document Revision

Each release is a **Document Revision** (submittable): new revision, effective date, change
summary, location, independent reviewer and approver (QM-005 §4.2, required to submit), and the
courses trained on the document with their retraining (TRN-700).

- Submitted with an effective date of today or earlier, it becomes the register's current
  revision: status Issued, effective date, approval, location, and the last review date.
- Effective later, it is shown on the register as approved and not yet effective, and the daily
  job (`register.apply_due_revisions`) makes it current on the date. Another revision of the same
  document can't be submitted until then.
- Cancelling it puts the register back exactly as it was. A revision that a later one replaced
  can't be cancelled until the later one is.
- A revision number can't be recorded twice for the same document.

## Periodic review (QM-005 §4.8)

Next Review Date is the later of the effective date and the last review, plus the review
interval (3 years by default; 0 for none). Thirty days before it is due, the process owner (or the
Quality Managers when there is none) gets a ToDo (`register.assign_due_reviews`). **Record Review**
on the form records a review with no change; a new revision counts as a review. The ToDo closes
when the review is no longer due.

## Import

`hse.patches.document_control_register` adds the 45 numbered rows of the Smartsheet list
(December 2026, `controlled_documents_seed.json`) and any document number already used by a
Document Revision or Training Requirement. It skips documents already on the register, so it can
be run again.

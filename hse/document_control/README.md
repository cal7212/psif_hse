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

## SOPs written in IMS

An **SOP** holds one revision of a procedure or policy in the PSIF SOP/Policy Template layout: purpose,
Scope, Roles and Responsibilities, Definitions, Instructions, References, Records and appendices. Lines
are typed as Item (4.1), Step (1.), Sub-step (A.), Bullet, Paragraph or Review Note and numbered on save.
The **PSIF SOP** print format matches the released SOPs. Unapproved, withdrawn and superseded copies are
marked on every page.

The **SOP Approval** workflow (QM-005 §4.2; `install.py`):

| Status | Who acts | Actions |
| --- | --- | --- |
| Draft | Author | Send for Review |
| In Review | Reviewer | Review Complete, Return to Author (with a reason) |
| Pending Approval | Approver | Approve, Return to Author (with a reason) |
| Approved | Quality Manager | Submit the Document Revision made for it, or Withdraw |
| Issued, Superseded | | Set by the register |

- The author can Recall an SOP until it is approved. Content is locked outside Draft.
- Author, reviewer and approver are three different people. The approver needs the **Document Approver**
  role: Management or an authorized designee. Give it to them after the first migrate.
- Review notes must be resolved before the review can be completed.
- Approval drafts the Document Revision, with the approval copied from the SOP. The document controller
  sets the retraining and submits it. On its effective date the SOP becomes Issued and the one before it
  Superseded. Cancelling the Document Revision reverses both.
- Employees see issued SOPs, and any they are writing, reviewing or approving (`permissions.py`).
- These rules are in the SOP controller, so editing the desk workflow does not get around them. The
  workflow is created once; a migrate does not overwrite changes made in the desk.

Start one with **Write SOP** on the Controlled Document. It opens the SOP in progress, or copies the
issued one into the next revision.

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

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

## SOPs loaded from Word

SOPs are written in Word and approved outside IMS. The approved Word or PDF file stays the official copy.
An **SOP** record holds the text of one revision, for reading, searching and printing with the
**PSIF SOP** print format. Prints say they are a copy. The Word file is not kept in IMS; pictures the
text needs are, as private files.

**Load from Word** on the SOP list or the Controlled Document (Quality Manager, System Manager):

1. Choose the approved .docx file (`sop_import.upload`).
2. Check the preview against the approval email: number, title, Revision Table and the whole text. Confirm
   the approver's IMS user, the effective date (the approval date by default) and the location of the
   official copy.
3. Load (`sop_import.load`). What happens depends on the register:

| The revision is | Result |
| --- | --- |
| New | SOP **Approved**, and a draft Document Revision with the approver and date from the Word file. Set the retraining and submit it: the SOP becomes **Issued** and the one before it **Superseded**. |
| Already current | SOP **Issued**. Only the text is added. |
| Approved, not yet effective | SOP **Approved**, and Issued on the effective date. |
| Loaded before | Its text and details are replaced. This is how to correct one. |

The file is refused, with the reason, when it has tracked changes, its newest revision has no approver or
date, the document is not on the register or is obsolete, the revision is older than the current one, or it
has something that can't be read (text box, chart, equation, footnote). Unresolved comments, review notes,
a title that differs from the register and text that looks like a password are warnings.

`word_reader.py` works out the numbers Word prints from the file's own numbering, so any set of sections
is kept. It compares what it read with the file's text and refuses the file if anything is missing.

Cancel an Approved SOP to withdraw it; that deletes its draft Document Revision. Employees see issued SOPs
only (`permissions.py`).

### Writing SOPs in IMS (turned off)

The **SOP Approval** workflow (QM-005 §4.2; `install.py`) is turned off, so there is one approval path.
While it is off, SOPs can only be loaded from Word. Turning it on (Workflow, SOP Approval, Is Active)
brings back Write SOP and this path:

| Status | Who acts | Actions |
| --- | --- | --- |
| Draft | Author | Send for Review |
| In Review | Reviewer | Review Complete, Return to Author (with a reason) |
| Pending Approval | Approver (**Document Approver** role) | Approve, Return to Author (with a reason) |
| Approved | Quality Manager | Submit the Document Revision made for it, or Withdraw |

Author, reviewer and approver are three different people, and content is locked outside Draft. These rules are
in the SOP controller, so editing the desk workflow does not get around them.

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

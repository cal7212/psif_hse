# Training Matrix (TRN-700 Rev 1)

Phase 1: the TRN-701 Employee Training Matrix, built from TRN-700 Rev 1 Appendix A (updated for
the T. Smith review: Outside Sales role, Manager codes, and the 4.9.3 conditional-course rule).
Phase 2: training records, competency evaluations, the Qualified Trainer register and the
Frappe Learning integration.
Phase 2b: skills built from courses, granted by manager authorization and mirrored to the
Frappe HR Employee Skill Map.

## What it does

- **Training Requirement**: one record per course (TRN-701 Part 1 row). Course ID is the
  controlled document number (e.g. SAF-0012). Holds avenue, delivery, verification, first-due
  rule, refresher, controlled document / revision / section, and R / C codes per Training Role.
- **Training Role**: Technician, Logistics, Customer Service, Outside Sales, Manager. Each maps to one or more
  Designations, Departments or Employee Groups. Use Employee Groups for work that doesn't follow
  job titles (e.g. a *Respirator Users* role mapped to a *Respirator Users* group): adding someone
  to the group assigns the training, removing them drops it (training history is kept).
- **Employee Training Matrix**: one per employee (TRN-701 Part 2). Created and updated
  automatically when an Employee is created or their designation, department, hire date or
  status changes. A daily job recalculates Due / Overdue / expiry.
- **Reports**: *Training Requirements Matrix* (Part 1) and *Training Matrix* (Part 2 grid).
- **Training Metric Snapshot**: monthly figures by department and avenue, written on the 1st,
  for trend charts in Frappe Insights.
- **Quality Metrics**: training compliance, overdue, high-hazard overdue and new-hire on-time
  metrics for Quality Goals / Quality Reviews, plus a "Training and Competency" starter goal.

## Status rules

| Status | Part 2 code | Meaning |
|---|---|---|
| Completed | C mm/dd/yy | Completed and current: Qualified |
| Due | D | Due (or refresher due) within 30 days |
| In Progress | IP | Started or awaiting verification: Not Qualified |
| Overdue | OD | Past due, or refresher / certificate lapsed: Not Qualified |
| Confirm Applicability | ? | Conditional (C) course the Manager has not confirmed |
| Not Applicable | — | Not required for this employee |

% Complete = completed required courses ÷ total required courses (Appendix A).

## Setup after deploying

1. Give the Training Coordinator the **Training Coordinator** role (created on migrate).
2. Training Requirement list → **Training Matrix → Load TRN-700 Appendix A**. This creates the
   five Training Roles and the HR, Safety and QMS courses. Technical courses are left for
   Managers to define (the Appendix A rows are illustrative).
3. Open each **Training Role** and add the Designations or Departments it covers. Roles named
   like an existing Designation or Department are mapped automatically.
4. Rename **SAF-TBD-ORIENT** (Safety Orientation) and **SAF-TBD-70E** (NFPA 70E) to their SAF
   numbers, and fill in the delivery and verification fields marked TBD.
5. **Re-sync All Employees** (Training Requirement or Training Role list).
6. Load existing training history: Data Import → Employee Training Matrix → Update Existing
   Records, setting *Completed On* (and *Certificate Expires On* for certifications) on the
   Training rows. From Phase 2, training records fill these in.
7. Conditional (C) courses (TRN-700 4.9.3): the employee's Manager decides whether each applies
   (for a Manager, the person they report to), and the Training Coordinator records it with
   **Confirm Conditional Courses** on the matrix, naming the Manager in *Decided By*. A Manager can
   also enter it themselves. Rows keep who decided, who recorded it and when; Applicability cannot
   be edited directly. A course still unconfirmed after 5 business days gets a ToDo for the
   Manager and the Training Coordinator.
8. Sites loaded before the T. Smith review: the migrate patch adds the **Outside Sales** role (codes copied from
   Customer Service) and raises the Manager codes (4.9.6: C wherever another role is R,
   R where every other role is R). Map Outside Sales to its Designations or Departments.

Courses due "upon assignment" have 0 days allowed, as in the SOP, so they show as Due on the
day they are assigned and Overdue the day after. Raise *Days Allowed* on a course for a grace
period.

## Phase 2: records, evaluations and Frappe Learning

- **Training Record (TRN-702)**: submitted records are locked; corrections are cancel and amend.
  One row per attendee with score, result, acknowledgment and certificate. Sources: Classroom,
  OJT, Read & Acknowledge, LMS Course (created automatically) and External Certificate.
- **Acknowledgment**: classroom, OJT and read-and-acknowledge records count only after each
  attendee acknowledges under their own login. Attendees are emailed a link to *My Training*.
- **Competency Evaluation (TRN-704)**: checklist from a *Competency Checklist Template*, overall
  Pass / Fail, basis Training or Prior Experience (evidence required). A failed evaluation is
  assigned to the employee's manager (Reports To) for retraining.
- **Qualified Trainer**: courses each trainer may train and evaluate, who designated them and
  their certification. A trainer must be Qualified in the course first; a course is suspended
  automatically while the certification is expired or the trainer's own qualification lapses.
  Active trainers get the **Qualified Trainer** role, which lets them create records and
  evaluations. High-hazard courses (*Requires Qualified Trainer*) only accept authorized
  trainers and evaluators.
- **Which evidence qualifies**: courses verified by quiz, acknowledgment, completion record or
  certificate are qualified by an acknowledged, passing training record. Courses verified by
  practical demonstration, observation, a TRN-704 checklist, or quiz and MVR review need a
  passing Competency Evaluation; until then the row is In Progress. Hand-entered history is
  kept unless newer evidence replaces it.

### Frappe Learning

- Each Training Requirement has an **LMS Course** field (added on migrate when Frappe Learning
  is installed). Employees who need the course are enrolled automatically.
- Finishing the course (100% progress, and every quiz passed at its pass mark, or 80% for
  quiz-verified courses) creates and submits a TRN-702 record. An LMS Certificate's expiry date
  is copied to the record.
- When a refresher falls due, the course's lesson progress is cleared so the employee retakes
  it. Set quizzes in refresher courses to allow enough attempts (*Max Attempts* 0 = unlimited).
- A **My Training** link is added to the Learning portal sidebar. It shows the employee's
  matrix, pending acknowledgments and training records.

### Setup for Phase 2

1. Set the **LMS Course** on each Training Requirement taught in Frappe Learning.
2. Add **Competency Checklist Templates** for courses verified by practical demonstration or a
   TRN-704 checklist (e.g. SAF-0024 LOTO, NFPA 70E, SAF-0002 Forklift).
3. Register **Qualified Trainers** and the courses they are authorized for.
4. Make sure each employee's **User ID** on the Employee record is their Learning login.

## Phase 2b: skills and the Frappe HR skill map

- **Skill Definition** (one per Frappe HR Skill): required courses, prerequisite skills (e.g.
  Mechanical before Technician), proficiency when authorized, optional authorization validity,
  and the Training Roles that need the skill (R / C). A role's skills bring their courses, and
  their prerequisites' courses, onto the matrix.
- **Eligibility vs authorization**: Qualified in every course and prerequisite makes the skill
  *Ready for Authorization* and assigns a ToDo to the employee's manager (Reports To, else HR
  Managers). Only a submitted **Skill Authorization** by that manager (or an HR Manager) grants it.
  It cannot be submitted early or by the employee.
- **Lapse**: if a course lapses or a prerequisite is lost, the skill is Lapsed (skills built on it
  too). Once requalified it needs a new authorization.
- **Target skills**: managers set development targets with a date (*Manager → Set Target Skill*).
  Their courses are added as **Dev** rows: tracked with due dates but outside compliance %,
  overdue counts and snapshots.
- **Frappe HR**: the Employee Skill Map shows authorized skills at their proficiency and
  needed skills at zero. Each Designation lists the skills its Training Role requires. Only
  skills with a Skill Definition are managed; other HR skills are untouched.
- **Managers** can open their direct reports' matrices to authorize skills, set targets and
  confirm conditional (C) courses.
- **Skill Matrix** report: employees × skills (A authorized, R ready, T in training, L lapsed).
- **Shop QC skills** (migrate patch `training_matrix_qc_skills`, `setup/qc_skills.py`):
  - Welding Workmanship Standard 4.3 shop tests for the common pairs: carbon steel MIG, flux-core
    and stick; stainless TIG and MIG; aluminum TIG and MIG. Each is tagged with its material group
    and process and lapses after 6 months without an accepted weld. Course TEC-10 is OJT on the
    standard (welders come with prior welding training); the shop test itself is the Skill
    Authorization, with positions and thickness in its Scope and the test record attached.
  - Welding Workmanship Welder (fallback for other pairs), Code Welder - AWS D1.1 (TEC-13), Weld
    Visual Inspector (TEC-11) and Dye Penetrant (PT) Examiner (TEC-12). These and the shop tests
    are authorized by the Quality Manager only (Standard 2.1.2).
  - QM-165 4.9.2: Pressure Test Inspector (TEC-14) and Final Release Inspector (TEC-15), also
    authorizable by the Quality Manager.
  - Blank skill fields on QC Stages are filled: Pressure Test Inspector on pump/motor, proof, hose
    and Field Test stages; Final Release Inspector on the other final release stages; on Frame &
    Weld (and any Weld Traceability Record stage), Weld Visual Inspector plus the workmanship and
    code welder skills. Skills already chosen are kept. Ticking Weld Traceability Record and
    Require Inspector Skill stays with the Quality Manager.
  - Re-run by hand: `bench --site <site> execute hse.training_matrix.setup.qc_skills.setup`.

`hrms` is now a required app.

## Who sees what

Set in **Role Permission Manager**. Any role with *Read* on a Training Matrix DocType (Employee
Training Matrix, Training Record, Competency Evaluation, Skill Authorization) sees every record;
add *Report* to run the Training Matrix, Skill Matrix and Training Requirements Matrix reports.
The Employee role (and the automatic Qualified Trainer role) is scoped instead: employees see
their own records and their direct reports'; trainers also see the records they trained or
evaluated.

## Phase 3: automation

### Settings

**Training Matrix Settings** (single page): who escalations go to (roles and / or people; HR
Manager by default), the escalation threshold (14 days overdue), whether the monthly email is
sent and who gets the company-wide version, the return-from-absence threshold (90 days) and the
certificate deadline for external training (10 business days).

### Overdue notices and escalation (TRN-700 §4.9)

- The day a required course goes overdue, the employee's manager (Reports To) gets a ToDo.
- After the escalation threshold, the escalation recipients get one email listing every item and
  a ToDo on each matrix. Each item escalates once; the dates are on the matrix row.

### Expiry reminders (TRN-700 §4.9)

Set in **Training Matrix Settings → Expiry Reminders** (`expiry_reminders.py`).

- **Employees** (daily, 06:00): when required, completed training reaches a *Remind At* point
  (default 90, 60, 30 days before expiry) the employee gets one email listing what expires, when,
  and what to do. Inside the last point, and after expiry, it repeats weekly until renewed. Each
  point is sent once; if someone enters the window late they get the nearest point only.
- **Course reopening**: with the first reminder the LMS course is reopened (lesson progress
  cleared) so it can be retaken straight away, quizzes included: only attempts made on or after
  the reopening date count toward the new record (earlier attempts stay as history). The daily
  30-day reopening still covers anything missed. Completing the course creates the TRN-702 record, which moves the expiry and starts a
  new reminder cycle.
- **Leadership** (Mondays, 07:30): everything expiring within the first point or already expired,
  by department, with days left, when each person was last reminded and their status (Not started,
  % in Learning, Awaiting evaluation, No LMS course), plus what was renewed in the last 7 days.
  Goes to *Leadership Summary To* roles / people, or the company-wide report recipients.
- Courses under an open Retraining Assignment are left to that assignment.
- The matrix row shows the expiry being reminded for, the last point sent and when.
- *Expiry Reminders* buttons on the settings page send either email now. PSIF IMS Email Settings
  switches each email off; course reopening still happens.

### Retraining reminders and company-wide retraining (TRN-700 §4.10)

- **Reminders**: an employee with open retraining is emailed at each *Retraining Remind At* point
  (Training Matrix Settings, default 7 and 3 days before the due date), then weekly once overdue
  with their manager copied. The email gives the reason and the source (e.g. the NCR number) and
  what to do: take the course, read and acknowledge, or attend the session. Online courses are
  reopened with the first reminder, except for Read & Acknowledge and Instructor-led retraining.
- **Get Employees** on a draft Retraining Assignment adds all active employees, or those in a
  Department, Training Role or Designation, or everyone trained on the listed courses. Managers
  without an assigner role get only their own team.
- More than 20 employees: the matrices are updated in the background after submit.
- Overdue retraining gives each manager **one** ToDo on the Retraining Assignment listing their
  people, instead of one per employee; escalation works the same way.

### Corrective actions on incidents and NCRs (`hse/hse/action_reminders.py`)

- Saving an Injury_Illness Report or Nonconformance Report gives each Assigned To user one ToDo
  for their open actions; it closes once all of them have a Completion Date.
- Reminders at each *Remind At* point in PSIF IMS Email Settings (default 7 and 3 days before
  due), then weekly once overdue. The first overdue reminder copies the Safety Manager
  (incidents) or Quality Manager (NCRs), or the escalation recipients if nobody holds the role.
- **Retraining Required** on the report asks which open Training action the retraining completes
  (or adds one on submit). Once everyone on the assignment has completed every course after its
  effective date, the action's Completion Date is filled in (daily). Employees who have left
  don't hold it open.
- The Monday leadership summary lists open retraining and overdue corrective actions by department
  (the assignee's department).

### Monthly status report

Every Monday at 07:00 the job checks for the first Monday of the month. Each manager gets their
team's report (% complete, training completed last month, due in 30 days, overdue); the
company-wide report by department goes to the report recipients.

### Retraining (TRN-700 §4.10)

A **Retraining Assignment** records every retraining trigger: who, which courses, effective date,
due date and why. Training completed before the effective date no longer counts for those
courses: the course shows Due (earlier training still holds) until the due date, then Overdue.

- **Incidents and NCR / CAPA**: *Create → Retraining Required* on an Injury_Illness Report or a
  Nonconformance Report opens an assignment linked to it (the injured employee is filled in).
- **Return from Absence**: *Manager → Return from Absence* on the matrix. At 90 days or more
  away it assigns the employee's high-hazard and practically evaluated courses, plus any added.
- **Transfers and promotions**: Frappe HR's Employee Transfer and Employee Promotion update the
  Employee, and the matrix follows (Supervisor Responsibilities is due 90 days after promotion).
- **Manager observation, audit findings**: create a Retraining Assignment directly.

### Document Revision (QM-005)

Document Revision now lives in the Document Control module (see `hse/document_control/README.md`)
and is picked from the **Controlled Document** register. When a document is released, the owner
records a **Document Revision**: number, new revision, effective date, change summary, approval and
its location. The courses trained on it are listed automatically; for each, the owner
chooses No Retraining, Read & Acknowledge or Instructor-led, with a due date. On submit the course
revision is updated, and everyone trained on the course gets a Retraining Assignment. For
Read & Acknowledge, a training record is also created and each employee acknowledges it on My
Training. Cancelling the revision reverses all of this.

### Training Requests (TRN-703)

Employees request training on My Training. The manager approves or rejects it (ToDo, then the
*Decision* buttons on the request); approved requests go to the Training Coordinator. For external
training the employee marks it completed, and the certificate is due to the Training Coordinator
within 10 business days; a reminder goes out once if it is late.

### Importing earlier LMS certificates

LMS certificates issued before the Training Matrix existed don't count automatically. Training
Requirement list → **Training Matrix → Import LMS History** previews every certificate held by an
active employee for a course linked to a Training Requirement, then creates one TRN-702 record per
certificate: dated its issue date, with its expiry, marked "Imported from LMS certificate" and
revision "unknown (imported)". Certificates whose quiz scores are below the pass mark are listed
but not imported, and nothing is imported twice, so it can be re-run safely.

### Insights dashboard: Learning batches

With Frappe Insights installed, the migrate creates the **LMS Batch Training Progress** workbook
(`insights_dashboard.py`) with a **Batch Course Completion** dashboard: progress for every member
of a Learning batch on each of the batch's courses, by Training Role, Department and member, with
Batch, Course, Department and Training Role filters.

- Two queries on the Site DB: *Batch Course Progress* (one row per member per course) and
  *Batch Progress by Training Role* (one row per member per course per role).
- Training Roles come from the Training Role mappings (Designation, Department, Employee Group),
  as the matrix sync assigns them. Role charts count only courses the role requires (R / C).
- **LMS Completion Rate** is 100% progress in Learning; **Qualified Rate** is the matrix row's
  qualification. They differ until quizzes pass and the TRN-702 record exists, and after a
  refresher reopens the course.
- The workbook is created once and never overwritten, so edits in Insights are kept. Share it
  with the Training Coordinator from Insights. To rebuild it, delete or rename it and run
  `bench --site <site> execute hse.training_matrix.insights_dashboard.setup`.

# Observed OpenEMR 8.5.0 Upstream Defects

> **Note:** Observed OpenEMR `8.5.0` upstream defects reproduced locally against
> the unmodified pinned container image (`compose.yaml`) via whole-database
> `CHECKSUM TABLE` and row-level diffs (`uv run chartwalker audit`).

---

## Bug 1: Lab results sign-off silently erases valid `'0'` values (and inserts blank rows)

- **Title:** Signing/saving lab results in `interface/orders/orders_results.php` erases valid `'0'` values (`empty("0") === true`)
- **Affected file(s):** `interface/orders/orders_results.php:588` (render) and `175-219` (POST save)
- **Severity:** High — silent clinical data loss on quantitative scores (`PHQ-2 = 0`, `GAD-7 = 0`, negative dipstick values)

### Root cause
Line `588` renders every existing result row using PHP's `empty()`:

```php
$result_result = empty($rrow['result']) ? '' : $rrow['result'];
```

Because `empty("0")` evaluates to `true` in PHP, any stored result of `"0"` renders as an empty HTML `<input>` field. When the clinician reviews and clicks **Sign Results** (or **Save**), lines `177` and `197` write the posted empty string `""` back to `procedure_result.result`. Additionally, lines `209-219` insert new blank `procedure_result` rows for displayed order-catalog lines lacking prior results.

### Minimal reproduction (verified live)
1. Seed a pending report (`procedure_report.review_status = 'received'`) containing `procedure_result.result = '0'` (e.g. `procedure_result_id = 2358`, LOINC `55758-7` PHQ-2 score `0`, patient `pid = 16`).
2. Open `/interface/orders/orders_results.php?review=1` for that patient and click **Sign Results** (`form_submit`).
3. **Observed:** `procedure_result_id = 2358` mutates `result`: `'0' -> ''` (silent zero erasure), and `+13` blank `procedure_result` rows are inserted on the report. In our 50-patient C-CDA cohort, **373 exact `'0'` results across 279 reports and 40 patients** are exposed to erasure on sign-off.
4. **Expected:** Valid numeric `'0'` results render as `"0"` and persist unchanged on Sign/Save.

### Suggested fix
Check `($rrow['result'] ?? '') === ''` (and similarly preserve explicit `'0'` in adjacent `$result_*` fields) instead of `empty($rrow['result'])`, and avoid inserting blank placeholder `procedure_result` rows when a line has no user-entered value or status change.

---

## Bug 2: Recall creation silently overwrites blank HIPAA consent to `'YES'` and deletes prior recalls

- **Title:** `MedEx\API::save_recall()` deletes all prior recalls for the patient and `reminder_appts.js` coerces NULL/blank HIPAA flags to `'YES'`
- **Affected file(s):** `interface/main/messages/js/reminder_appts.js:66-80` and `library/MedEx/API.php:1418-1460`
- **Severity:** High — silent deletion of earlier follow-up recalls and unauthorized opt-in consent mutation (`hipaa_voice: '' -> 'YES'`)

### Root cause
1. `interface/main/messages/js/reminder_appts.js:66-80` checks `=== 'NO'` and selects `"YES"` for any other value (`''`, `null`, unset):
   ```js
   if (obj.hipaa_voice === 'NO') {
       $("#new_voice_no").prop('checked', true);
   } else {
       $("#new_voice_yes").prop('checked', true);
   }
   ```
2. `library/MedEx/API.php:1418-1441` (`save_recall()`) unconditionally calls `$this->delete_Recall($pid)` (`DELETE FROM medex_recalls WHERE r_pid = ?`, line `1459`), wiping every existing recall for that patient before inserting the new one, and immediately writes `patient_data.hipaa_allowemail`, `hipaa_voice`, and `hipaa_allowsms` back from the form.

### Minimal reproduction (verified live)
1. Select a patient with blank `patient_data.hipaa_voice` (`''` — **50 of 50** C-CDA-imported patients in our cohort) and `0` rows in `medex_recalls` (`pid = 33`).
2. Create Recall 1 via **Messages > Add Recall** (`reason = "First recall"`, `2030-05-07`).
3. Create Recall 2 for the same patient (`reason = "Second recall"`, `2030-06-07`).
4. **Observed:** Recall 1 mutates `patient_data.hipaa_voice`: `'' -> 'YES'` without consent input. Recall 2 increases `MAX(medex_recalls.r_ID)` `1 -> 2` while `COUNT(*)` remains `1` — `"First recall"` is silently deleted.
5. **Expected:** Unset/blank HIPAA flags stay blank unless explicitly changed, and adding a second recall preserves existing recalls (`COUNT(*) = 2`).

### Suggested fix
Handle unknown/empty HIPAA states distinctly from `'YES'` in `reminder_appts.js`, and remove the blind `$this->delete_Recall($pid)` call from `save_recall()` (or key updates strictly on an explicit recall ID).

---

## Bug 3: FHIR `CapabilityStatement` advertises `Organization` writes that fail in `FhirOrganizationInsuranceService` (plus `Practitioner` username bug)

- **Title:** FHIR R4 `CapabilityStatement` advertises `Organization` `create`/`update`, but insurance organizations hit `FhirServiceBaseEmptyTrait` and throw a `TypeError`
- **Affected file(s):** `src/Services/FHIR/FhirOrganizationService.php:139-148`, `src/Services/FHIR/Organization/FhirOrganizationInsuranceService.php:34-36`, `src/Services/FHIR/Traits/FhirServiceBaseEmptyTrait.php:42-50`, `src/Services/FHIR/FhirServiceBase.php:173-177`; also `src/Services/FHIR/FhirPractitionerService.php:308-314`
- **Severity:** Medium — false `CapabilityStatement` capability advertisement causing runtime server errors (`TypeError`) or unintended user-account creation

### Root cause
- `GET /apis/default/fhir/metadata` advertises `create` and `update` on `Organization`.
- `FhirOrganizationService::insert()` (`139-148`) routes insurance-type `Organization` resources to `$this->insuranceService->insert($fhirResource)`.
- `FhirOrganizationInsuranceService` uses `FhirServiceBaseEmptyTrait`, whose `insertOpenEMRRecord()` and `updateOpenEMRRecord()` return `null` (`void`), violating `FhirServiceBase::insert(): ProcessingResult`.
- Separately, `CapabilityStatement` advertises `Practitioner` `create`/`update`, while `FhirPractitionerService::insertOpenEMRRecord()` (`308-314`) unconditionally synthesizes `username = uniqid(...)` rather than supporting non-login address-book specialists (`abook_type = 'spe'`).

### Minimal reproduction & live OAuth2 FHIR R4 write-probe results (`uv run chartwalker audit`)

Executed live against local OpenEMR `8.5.0` via `src/chartwalker/fhir_probe.py`
(OAuth2 SMART discovery, dynamic client registration, password-grant token
acquisition, and MariaDB row/checksum verification; full table in
[docs/ehr-audit.md](ehr-audit.md)):

- **Positive baselines (`2/2` created):**
  - `POST /apis/default/fhir/Patient` -> HTTP `201` (`patient_data` `+1` row)
  - `POST /apis/default/fhir/AllergyIntolerance` -> HTTP `201` (`lists(type='allergy')` `+1` row)
- **Live divergences (`6/6` gaps/illusions proven):**
  - `POST /apis/default/fhir/Organization` (insurance type) -> HTTP `400`, `insurance_companies` delta `0` (despite `CapabilityStatement` advertising `create`/`update`)
  - `POST /apis/default/fhir/Practitioner` (specialist) -> HTTP `400`, `users` delta `0` (despite `CapabilityStatement` advertising `create`/`update`)
  - `POST /apis/default/fhir/Observation` (non-vitals laboratory) -> HTTP `400`, `0` rows added (`FhirObservationService` restricts writes to vital signs while advertising `create`)
  - `PUT /apis/default/fhir/Appointment/{uuid}` -> HTTP `404`, `0` rows changed (update unsupported)
  - `POST /apis/default/fhir/DiagnosticReport` -> HTTP `405` Not Implemented, `0` rows changed
  - `POST /apis/default/fhir/MedicationRequest` -> HTTP `201` partial-table gap: writes `prescriptions` (`+1` row) while `lists(type='medication')` delta is `0`, leaving the chart's dashboard medication list unupdated

### Suggested fix
Either implement `insertOpenEMRRecord()` / `updateOpenEMRRecord()` in `FhirOrganizationInsuranceService` backed by `InsuranceCompanyService`, or document/return a structured `ProcessingResult` validation error instead of falling through to a `null` return in `FhirServiceBaseEmptyTrait`.

---

## Bug 4: Opening `Manage Duplicates` mutates `patient_data` on HTTP GET and leaves `pid = 1` stuck at `SCORE_PENDING` (`-9`)

- **Title:** HTTP GET of `interface/patient_file/manage_dup_patients.php` rewrites `patient_data.last_updated` for all patients and leaves lowest `pid` stuck at `dupscore = -9`
- **Affected file(s):** `interface/patient_file/manage_dup_patients.php:48-53` and `src/Services/Patient/DuplicatePatientService.php:47,161-195`
- **Severity:** Medium — breaks HTTP GET read idempotence, corrupts `patient_data.last_updated` timestamps for incremental/FHIR `_lastUpdated` syncs, and mis-scores `pid = 1`

### Root cause
1. `manage_dup_patients.php:52` defaults `duplicate_patient_rescore_on_load` to `true`, running `DuplicatePatientService::recalculateAllScores()` on every page view without saving or confirming.
2. `recalculateAllScores()` sets `dupscore = self::SCORE_PENDING` (`-9`) for all non-unique rows (`164`) and recomputes scores using `WHERE p1.dupscore = -9 AND p2.pid < p1.pid` (`180`). Because no row satisfies `p2.pid < 1`, the minimum `pid` (`pid = 1`) never enters the batch update loop and remains permanently at `dupscore = -9`.
3. Every other patient receives an unconditional `UPDATE patient_data SET dupscore = ? WHERE pid = ?` (`187`), refreshing MySQL's `last_updated` timestamp on **50 / 50 patients**.

### Minimal reproduction (verified live)
1. Restore golden snapshot (`patient_data.dupscore` = `0` for `pid = 1`, historical `last_updated`).
2. Open `/interface/patient_file/manage_dup_patients.php` inside the UI (no clicks or form posts).
3. **Observed:** Non-noise `patient_data` diffs show `~50` modified rows: `last_updated` changed on all **50 / 50** patients, and `pid = 1` changed `dupscore`: `0 -> -9`.
4. **Expected:** Viewing the duplicates report performs zero database writes, `last_updated` stays unchanged unless demographic fields change, and minimum `pid` receives score `0` (not `-9`).

### Suggested fix
Move full-table rescoring behind an explicit POST button/background trigger (defaulting on-load rescore to `false`), skip `UPDATE` when `dupscore` is unchanged, and ensure `ORDER BY p1.pid` resets the lowest-`pid` sentinel from `SCORE_PENDING` (`-9`) to `0` (`LE(..., 0)` / post-pass cleanup).

---

## Bug 5: Prescription editor silently fabricates `start_date`, stores inactive as `-1`, and deactivates `lists` on unrelated edits

- **Title:** Prescription editor pre-fills today as `start_date` when NULL and silently deactivates matching `lists(type='medication')` rows by default
- **Affected file(s):** `templates/prescription/general_edit.html.twig:155,160` and `controllers/C_Prescription.class.php:311-316`
- **Severity:** Medium — fabricates undocumented prescription start dates and mutates active medication lists when editing or discontinuing prescriptions

### Root cause
1. `templates/prescription/general_edit.html.twig:160` passes `prescription.start_date|shortDate|attr`, which defaults `NULL` `start_date` values (true for **324 / 324** C-CDA-imported prescriptions in our cohort) to today's date in the input field. Saving any edit without manually clearing that field persists `start_date = today`.
2. `controllers/C_Prescription.class.php:312-313` coerces an unchecked `Currently Active` checkbox into `active = -1` (with `end_date` unchanged).
3. Because `"Add to Medication List"` defaults to `No` on edit, saving syncs `lists.activity = 0` for the identically titled `lists(type='medication')` row even when the prescription remains active or when intending only to inspect/adjust a prescription field.

### Minimal reproduction (verified live)
1. On imported prescription `id = 29` (`pid = 3`, `start_date = NULL`, `active = 1`), open `Prescriptions > Edit`, uncheck `Currently Active`, enter required `Quantity = 1`, and click Save without clearing `Starting Date`.
2. **Observed:** `prescriptions.id = 29` silently gains `start_date = <today>` (`None -> '2026-11-21'`) and `active: 1 -> -1`; `lists.id = 125` mutates `activity: 1 -> 0` (while `enddate` stays `NULL`).
3. **Expected:** `NULL` `start_date` stays blank unless explicitly entered, and viewing/editing a prescription preserves explicit `lists.activity` state unless changed intentionally.

### Suggested fix
Preserve blank/NULL `start_date` in the template filter when `$prescription->start_date` is empty, and only update `lists.activity` when the clinician explicitly selects a medication-list action.

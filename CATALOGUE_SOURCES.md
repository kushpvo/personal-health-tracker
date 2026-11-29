# Catalogue source intake

These sources support identity, unit, and alias review. Record the source package and exact supporting record for each proposed mapping. All mappings below are candidates for the pilot.

| Source | Release | Acquisition status as of 2026-11-29 |
| --- | --- | --- |
| LOINC | 2.83 · 2026-08-19 | Verified `Loinc_2.83.zip` against publisher MD5 `057ddf203164705d5a4c3604257060a4`. ZIP integrity passed. The archive includes `LoincLicense_5.8.txt` and the pilot records in `LoincTable/Loinc.csv`. [Download](https://loinc.org/downloads) · [License](https://loinc.org/license) |
| UCUM | 2.2 · 2024-06-17 | Retrieved `ucum-essence.xml` at the published `v2.2` commit. The XML declares version 2.2 and SHA-256 is recorded below. The artifact guide refers to 2.3, while the publisher's tagged release and the retrieved XML show 2.2. Use the verified 2.2 artifact for review. [Published tag](https://github.com/ucum-org/ucum/releases/tag/v2.2) · [Artifact guide](https://ucum.org/docs/artifacts) · [License](https://ucum.org/license) |
| Common Lab Codes for India (CLCI) | 2026-06-29 · based on LOINC 2.82 | Verified ZIP integrity and all 1,473 CSV records against the published count. Recorded local fingerprints for reproducibility. The publisher release page and notes provide the release metadata. [National releases](https://www.nrces.in/services/national-releases#lab_codes) · [Release notes](https://www.snomedctnrc.in/download/files/pdf/CommonLabCodesForIndia_ReleaseNotes_20260629.pdf) |

## Verify local copies

Run these commands from a directory outside the checkout. For LOINC and CLCI, first download the files through the publishers' pages above. Retain any license and notices supplied with the downloads.

```sh
curl --fail --location --output ucum-essence.xml \
  https://raw.githubusercontent.com/ucum-org/ucum/d060c6d3dfe3b0deb196c190b8024d95385e0b92/ucum-essence.xml
printf '%s  %s\n' dfccea1b5dc284245ebae97edd1dc03c45864da4e87df55bc9851797b4fd0b61 ucum-essence.xml | shasum -a 256 -c

openssl dgst -md5 Loinc_2.83.zip
unzip -tq Loinc_2.83.zip
unzip -tq common-lab-codes-for-india-20260629.zip
shasum -a 256 Loinc_2.83.zip common-lab-codes-for-india-20260629.zip
unzip -p common-lab-codes-for-india-20260629.zip '*/common-lab-codes-for-india.csv' | shasum -a 256
```

| File | Locally computed SHA-256 |
| --- | --- |
| `Loinc_2.83.zip` | `077a0718e87d8309ffe3a673f75b836a8e783dc36a646413ef97c71c12eab27e` |
| `common-lab-codes-for-india-20260629.zip` | `d9db3941acdb7c5109b660e38a633076149230d35f0050a503ff156c927f3009` |
| CLCI CSV member | `7f9932d4ff2366fb4f3854ab3544c151e36e3751f99f97f2a36810be7723e4b9` |

The CLCI ZIP and CSV digests fingerprint the downloaded files. A publisher digest was unavailable in the release metadata and package.

For LOINC, use the publisher's MD5 to check the archive and retain the locally computed SHA-256 for reproducibility. Within the main LOINC table, record the `LOINC_NUM` and verify component, property, time aspect, system, scale, method, status, and any `EXTERNAL_COPYRIGHT_NOTICE`. For UCUM, cite the case-sensitive unit or prefix `Code` entries supporting the expression and keep the lab's observed spelling separate. For CLCI, record the CSV row using its general name and LOINC code together. Capture the exact release, record locator, checksum, intended use, mapping rationale, and review status for each proposed seed record.

## Reuse terms to carry into seed review

- LOINC's published terms distinguish full package distribution from incorporating selected records. For selected records, carry the required LOINC notice, the original identifier and an official display name, and any applicable third-party notices or terms. [LOINC license, sections 9–10 and third-party notices](https://loinc.org/kb/license)
- The UCUM license requires accompanying notices for distribution of the complete work and restricts modification. Use the release XML as a read-only reference. [UCUM license, section 3](https://ucum.org/license)
- The CLCI archive contains `NOTICE.txt` and `README.txt`. The notice reserves C-DAC rights and refers to the LOINC license for LOINC content. Neither file grants redistribution permission for the C-DAC labels. Keep the package and its labels as local review evidence pending explicit reuse terms. [CLCI release notes](https://www.snomedctnrc.in/download/files/pdf/CommonLabCodesForIndia_ReleaseNotes_20260629.pdf)

## Verified source rows for the pilot

LOINC locators below are `LOINC_NUM` values in `LoincTable/Loinc.csv`. The 19 inspected terms are active and have empty `EXTERNAL_COPYRIGHT_NOTICE` fields. All laboratory terms have point-in-time and quantitative axes. Method is unspecified except for the noted HbA1c variants. CLCI locators are one-based data record numbers, excluding the header, paired with the LOINC code. For all 11 listed CLCI records, the six-axis fully specified name and long common name matched the corresponding LOINC 2.83 record. Local CLCI general names can be inspected at those locators.

| Legacy row | Verified LOINC identity and mapping rationale | CLCI record · LOINC code |
| --- | --- | --- |
| Glucose · `legacy-005` | Serum/plasma mass `2345-7` (mg/dL) and substance `14749-6` (mmol/L). Explicit fasting variants `1558-6` and `14771-0` require fasting context. | 297 · `1558-6`, 402 · `2345-7` |
| HbA1c · `legacy-006` | Blood HbA1c/total hemoglobin mass fraction `4548-4` (%) with HPLC `17856-6` and electrophoresis `4549-2` variants. IFCC-standardized substance fraction `59261-8` uses mmol/mol. Review reporting-standard conversion separately. | 342 · `17856-6` |
| Ferritin · `legacy-011` | Serum/plasma mass concentration `2276-4` (ng/mL). Confirm specimen for candidate aliases. | 230 · `2276-4` |
| Hemoglobin · `legacy-013` | Blood mass concentration `718-7` (g/dL). Scope aliases to blood hemoglobin. | 348 · `718-7` |
| Creatinine · `legacy-014` | Serum/plasma mass `2160-0` (mg/dL) and substance `14682-9` (umol/L). Urine mass `2161-8` is a distinct specimen. | 61 · `2161-8`, 196 · `2160-0`, 1120 · `14682-9` |
| Free T3 · `legacy-055` | Serum/plasma mass `3051-0` (pg/mL) and substance `14928-6` (pmol/L). The legacy default unit aligns with the substance property, while its code denotes mass. | 179 · `3051-0` |
| Reverse T3 · `legacy-080` | Serum/plasma mass concentration `3052-8` (pg/mL). The duplicated legacy `3051-0` denotes Free T3. | No matching record for `3052-8` |
| Lp(a) · `legacy-088` | Serum/plasma mass `10835-7` (mg/dL) and substance `43583-4` (nmol/L) remain separately scoped, with no universal conversion. Legacy `10190-7` identifies a narrative mental status finding. | 1258 · `10835-7`, 1272 · `43583-4` |

The unit strings are LOINC examples. For these expressions, the pinned UCUM XML contains gram as base-unit `g`, unit codes `L`, `mol`, and `%`, and prefix codes `d`, `m`, `u`, `n`, and `p`. These entries support the unit syntax. C05 still needs to verify concept-specific conversions and comparability.

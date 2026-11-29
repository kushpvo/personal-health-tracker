# Catalogue source intake

These sources support identity, unit, and alias review. The source package and the exact supporting record must accompany each proposed mapping. Nothing on this page is an approved runtime seed, clinical interval, or conversion rule.

| Source | Candidate pin | Acquisition and review |
| --- | --- | --- |
| LOINC | 2.83, released 2026-08-19 | Download `Loinc_2.83.zip` with a LOINC account. Verify the publisher checksum, compute SHA-256 of the acquired file, and record exact row identifiers. Record the required notices and any restrictions before reuse. [Download](https://loinc.org/downloads) · [License](https://loinc.org/license) |
| UCUM | 2.3 | Acquire the release artifact `ucum-essence.xml`; record its release, URL, and SHA-256. Preserve case-sensitive codes and keep observed spelling separate. Review the license before redistributing artifacts. [Release artifacts](https://ucum.org/docs/artifacts) · [License](https://ucum.org/license) |
| Common Lab Codes for India | Pending package intake | Acquire the release and corresponding notes from NRCeS. Record the exact release, archive digest, and package terms. Treat mappings as candidates and verify them against the pinned LOINC term and actual measurement context. [National releases](https://nrces.in/services/national-releases) |

Keep downloaded packages outside the repository until redistribution terms are confirmed. The runtime manifest needs the exact source release, record locator, checksum, purpose, and review status. Public source pages were checked during planning. The bulk packages still need acquisition and local verification.

For the thyroid pilot, the published LOINC terms show that `3051-0` identifies free T3 by mass concentration and `3052-8` identifies reverse T3 by mass concentration, both in serum or plasma. The legacy Free T3 entry lists `pmol/L` as its default, so the units and property must be reviewed together. Record the exact versioned evidence before promoting either mapping. [Free T3 term](https://loinc.org/3051-0) · [Reverse T3 term](https://loinc.org/3052-8)

The legacy Lp(a) code `10190-7` refers to a mental status observation. Quarantine that identifier, fixed conversion factors, and unsourced bands in `compatibility-overrides.json` while retaining the frozen seed for audit. Review the mass and molar Lp(a) terms separately. [Legacy code](https://loinc.org/10190-7) · [Mass term](https://loinc.org/10835-7) · [Molar term](https://loinc.org/43583-4) · [NLA statement on conversion](https://www.lipid.org/resource/lipoproteina-and-its-role-in-cardiovascular-risk/)

## Pilot evidence to verify against the acquired release

| Legacy row | Public term check | Review before approval |
| --- | --- | --- |
| Glucose | `2345-7` identifies serum/plasma mass concentration. [Term](https://loinc.org/2345-7) | Verify separate specimen, fasting challenge, and substance-concentration mappings. |
| HbA1c | `4548-4` identifies an HbA1c/total hemoglobin ratio in blood. [Term](https://loinc.org/4548-4) | Check the reporting standard for percentage and mmol/mol records, and validate any directional transformation from its primary source. |
| Ferritin | `2276-4` is serum/plasma mass concentration. [Term](https://loinc.org/2276-4) | Confirm unit spelling and specimen before promoting aliases. |
| Hemoglobin | `718-7` is blood mass concentration. [Term](https://loinc.org/718-7) | Verify that each observed label refers to blood hemoglobin in the intended assay context. |
| Creatinine | `2160-0` is serum/plasma mass concentration. [Term](https://loinc.org/2160-0) | Verify the specimen and property for alternate units, and keep urine measurements separate. |
| Free T3 | `3051-0` is mass concentration and `14928-6` is substance concentration. [Mass term](https://loinc.org/3051-0) · [Molar term](https://loinc.org/14928-6) | Match the term to the reported measurement property and review any approved comparability rule. |
| Reverse T3 | `3052-8` is reverse T3 mass concentration. [Term](https://loinc.org/3052-8) | Resolve the duplicated legacy code only after checking the exact pinned row. |
| Lp(a) | Separate active terms for molar and mass concentration. [Molar term](https://loinc.org/43583-4) · [Mass term](https://loinc.org/10835-7) | Use separately scoped concepts and leave the universal conversion absent. |

# HIPAA Safe Harbor identifiers vs what phi_scan.py does

Source: 45 CFR 164.514(b)(2) and HHS "Guidance Regarding Methods for De-identification of PHI".
This table is an engineering map, not legal advice.

| # | Safe Harbor identifier | detection | redaction |
|---|---|---|---|
| A | Names | name-like column names; values of those columns found in other columns; "Pt/Mr/Mrs/Ms/Dr/Patient Name" in text | `[NAME_<hmac>]` |
| B | Geographic units smaller than a state (street, city, county, ZIP, ...) | address/city/zip column names; "123 Oak St" pattern in text | street/city placeholder; ZIP -> first 3 digits, `000` for restricted 3-digit areas |
| C | All elements of dates (except year) related to an individual; ages > 89 | date-like column names (dob, admit, discharge, service...); ISO, US and "Mon d, yyyy" dates in text; age columns | year only; years implying age > 89 -> `<=YYYY`; age > 89 -> `90+` |
| D | Telephone numbers | phone column names; NANP pattern | token |
| E | Fax numbers | `fax` column names; NANP pattern | token |
| F | Email addresses | column names; email pattern | token |
| G | Social Security numbers | column names; `ddd-dd-dddd` (invalid ranges excluded) | token |
| H | Medical record numbers | mrn/patient_id/chart column names; `MRN 1234567` pattern | token |
| I | Health plan beneficiary numbers | member/subscriber/policy/medicaid column names | token |
| J | Account numbers | account/card column names; Luhn-valid 13-19 digit numbers | token |
| K | Certificate/license numbers | license/certificate/passport/DEA column names | token |
| L | Vehicle identifiers incl. plates | vin/plate column names; 17-char VIN pattern | token |
| M | Device identifiers and serial numbers | device_id/serial/imei/udi column names | token |
| N | URLs | column names; `http(s)://` | token |
| O | IP addresses | column names; IPv4 pattern | token |
| P | Biometric identifiers | biometric/photo/fingerprint column names | placeholder |
| Q | Full-face photographs | column names only (no image analysis) | placeholder |
| R | Any other unique identifying number, characteristic or code | NOT DETECTED unless the column name matches a rule above | - |

Known gaps (do not over-claim):
- Names in free text are only caught via the file's own name columns or title prefixes.
- IPv6, international phone formats, non-US IDs and dates like "the 3rd of May" are not covered.
- The restricted ZIP3 list is from the 2000 Census figures in HHS guidance; check the current list.
- Quasi-identifiers (rare diagnosis + small town + year) can still re-identify people.
- Tokens are keyed HMACs: anyone with the salt can test guesses. Treat the salt as a secret.

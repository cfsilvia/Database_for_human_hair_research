from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from copy import copy
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock, local
from time import monotonic, sleep, time
from urllib.parse import parse_qs, urlsplit
import json
import math
import re
import sys

import requests
from bs4 import BeautifulSoup
from openpyxl import load_workbook
from openpyxl.cell.rich_text import CellRichText
from openpyxl.utils import get_column_letter


SOURCE = Path("data/incoming/Medicines.xlsx")
OUTPUT = SOURCE.with_name("Medicines_with_ATC.xlsx")
REGISTRY = "https://registries.health.gov.il/api/Medicines/"
WHO = "https://atcddd.fhi.no/atc_ddd_index/"
LENGTHS = (1, 3, 4, 5, 7)
CODE_PATTERN = re.compile(r"[ABCDGHJLMNPRSV](?:[0-9]{2}(?:[A-Z](?:[A-Z](?:[0-9]{2})?)?)?)?")
HUMAN = "\u05dc\u05d0"
VETERINARY = "\u05db\u05df"
THREAD = local()
CACHE = Path(sys.argv[1])
REGISTRY_INTERVAL = 0.35
REGISTRY_COOLDOWN = 305
REGISTRY_LOCK = Lock()
next_registry_request = 0.0


def wait_for_registry():
    global next_registry_request
    while True:
        with REGISTRY_LOCK:
            delay = next_registry_request - monotonic()
            if delay <= 0:
                next_registry_request = monotonic() + REGISTRY_INTERVAL
                return
        sleep(delay)


def pause_registry(seconds):
    global next_registry_request
    with REGISTRY_LOCK:
        next_registry_request = max(next_registry_request, monotonic() + seconds)


def fetch(url, *, params=None, body=None):
    if not hasattr(THREAD, "session"):
        THREAD.session = requests.Session()
    is_registry = url.startswith(REGISTRY)
    for attempt in range(4):
        try:
            method = "GET" if body is None else "POST"
            if is_registry:
                wait_for_registry()
            response = THREAD.session.request(method, url, params=params, json=body, timeout=(10, 25))
            content_type = response.headers.get("Content-Type", "")
            if is_registry and (
                response.status_code in (202, 429)
                or (response.ok and "json" not in content_type)
            ):
                retry = response.headers.get("Retry-After", "")
                delay = max(int(retry), REGISTRY_COOLDOWN) if retry.isdigit() else REGISTRY_COOLDOWN
                pause_registry(delay)
                if attempt == 3:
                    raise ValueError(f"Registry is still throttling requests ({response.status_code})")
                print(f"Registry throttled a request ({response.status_code}). Pausing for {delay}s.", flush=True)
                continue
            if response.status_code not in (429, 500, 502, 503, 504):
                response.raise_for_status()
                return response
            response.raise_for_status()
        except requests.HTTPError as error:
            if error.response.status_code not in (429, 500, 502, 503, 504) or attempt == 3:
                raise
            retry = error.response.headers.get("Retry-After", "")
            sleep(min(int(retry), 60) if retry.isdigit() else 2 ** attempt)
        except (requests.ConnectionError, requests.Timeout):
            if attempt == 3:
                raise
            sleep(2 ** attempt)
    raise RuntimeError(f"Could not retrieve {url}")


def registry_result(endpoint, *, params=None, body=None):
    data = fetch(REGISTRY + endpoint, params=params, body=body).json()
    if data.get("statusCode") != 200 or "returnObject" not in data:
        raise ValueError(f"Registry returned status {data.get('statusCode')}")
    return data["returnObject"]


def registration_number(value):
    return "".join(str(value).split())


def registry_ids():
    body = {"sortBy": "tradeNameHeb", "sortDirection": "asc", "maxResult": 6000, "pageNumber": 0}
    catalog = registry_result("GetMedicines", body=body)
    records = catalog["medicinesList"]
    if catalog["totalRows"] > len(records):
        page_size = len(records)
        if page_size == 0:
            raise ValueError("The public registry returned an empty page")
        body["maxResult"] = page_size
        for page in range(1, math.ceil(catalog["totalRows"] / page_size)):
            body["pageNumber"] = page
            records.extend(registry_result("GetMedicines", body=body)["medicinesList"])
    if len(records) != catalog["totalRows"]:
        raise ValueError("Registry product count changed during the lookup")

    ids = defaultdict(set)
    for record in records:
        if record.get("regNumber") and record.get("medicineId") is not None:
            ids[registration_number(record["regNumber"])].add(record["medicineId"])
    return ids


def medicine_codes(item):
    reg, medicine_id = item
    try:
        values = registry_result("GetMedicineAtc", params={"medicineId": medicine_id})
        if not isinstance(values, list) or any(
            not isinstance(row, dict) or not str(row.get("atcCode") or "").strip() for row in values
        ):
            raise ValueError("Unexpected ATC record format")
        codes = sorted({str(row["atcCode"]).strip().upper() for row in values})
        return reg, codes, ""
    except (requests.RequestException, ValueError) as error:
        return reg, [], str(error)


def fetch_who_codes(prefix):
    try:
        page = fetch(WHO, params={"code": prefix, "showdescription": "no"})
        soup = BeautifulSoup(page.content, "html.parser")
        labels = {}
        for link in soup.select('a[href*="code="]'):
            code = parse_qs(urlsplit(link["href"]).query).get("code", [""])[0]
            label = link.get_text(" ", strip=True)
            if label and CODE_PATTERN.fullmatch(code) and label != "Show text from Guidelines":
                labels[code] = label
        return prefix, labels, ""
    except (requests.RequestException, ValueError) as error:
        return prefix, {}, str(error)


def retrieve(items, worker, cache_name, workers, interval):
    path = CACHE / cache_name
    saved = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                key, item, value, error = json.loads(line)
            except ValueError:
                continue
            if not error:
                saved[key] = (item, value)
    items = dict(items)
    results = {key: value for key, (item, value) in saved.items() if key in items and items[key] == item}
    pending = [item for key, item in items.items() if key not in results]
    errors = {}
    print(f"{cache_name}: {len(results)} cached, {len(pending)} to retrieve", flush=True)
    with path.open("a", encoding="utf-8") as file, ThreadPoolExecutor(max_workers=workers) as pool:
        for count, (key, value, error) in enumerate(pool.map(worker, pending), 1):
            if error:
                errors[key] = error
            else:
                results[key] = value
            item = items[key]
            file.write(json.dumps([key, item, value, error], ensure_ascii=False) + "\n")
            if count % interval == 0 or count == len(pending):
                file.flush()
                print(f"{cache_name}: {count}/{len(pending)} fetched, {len(errors)} errors", flush=True)
    return results, errors


def get_labels(codes):
    prefixes = {code[:5] for code in codes if CODE_PATTERN.fullmatch(code)}
    # Fetch each ATC group once. Its page contains its ancestors and all level 5 codes.
    pages, errors = retrieve(
        ((prefix, prefix) for prefix in sorted(prefixes)), fetch_who_codes, "who.jsonl", 5, 75
    )
    labels = {}
    for page_labels in pages.values():
        for code, label in page_labels.items():
            if code in labels and label != labels[code]:
                raise ValueError(f"Inconsistent WHO labels for {code}")
            labels[code] = label
    return labels, errors


def atc_cells(raw_codes, labels, who_errors, registry_labels=None):
    registry_labels = registry_labels or {}
    cell_codes = [set() for _ in LENGTHS]
    issues = []
    paths = set()
    for code in raw_codes:
        if not CODE_PATTERN.fullmatch(code):
            issues.append(f"Outside human ATC format: {code}")
            continue
        paths.add(code)
        for index, length in enumerate(LENGTHS):
            if length <= len(code):
                cell_codes[index].add(code[:length])

    incomplete = sorted(code for code in paths if len(code) < 7 and not any(
        other != code and other.startswith(code) for other in paths
    ))
    if incomplete:
        issues.append("Registry provides no more specific code for: " + ", ".join(incomplete))

    cells = []
    missing = set()
    registry_only = set()
    for codes in cell_codes:
        entries = []
        for code in sorted(codes):
            if code in labels:
                entries.append(f"{code} - {labels[code]}")
            elif code in registry_labels:
                entries.append(f"{code} - {registry_labels[code]}")
                registry_only.add(code)
            else:
                missing.add(code)
        cells.append("\n".join(entries) or None)
    unresolved = sorted({code[:5] for code in paths if code[:5] in who_errors})
    if unresolved:
        issues.append("WHO index lookup unresolved: " + ", ".join(unresolved))
    if missing:
        issues.append("Official English label unavailable: " + ", ".join(sorted(missing)))
    if registry_only:
        issues.append("Registry labels used for codes absent from the WHO index: " + ", ".join(sorted(registry_only)))
    if not raw_codes:
        issues.append("No ATC code recorded by the registry")
    return tuple(cells), issues


def write_workbook(book, humans, codes_by_reg, lookup_issues, labels, who_errors, registry_labels=None):
    sheet = book.active
    for row in sheet.iter_rows(max_col=12):
        for cell in row:
            if cell.value == "":
                cell.value = CellRichText()
    for level in range(1, 6):
        cell = sheet.cell(1, 12 + level, f"ATC Level {level}")
        cell._style = copy(sheet["L1"]._style)
        sheet.column_dimensions[cell.column_letter].width = 42
    sheet.auto_filter.ref = f"A1:Q{sheet.max_row}"

    review = book.create_sheet("ATC Review")
    review.append(["Registration number", "Medicine", "Reason"])
    review.freeze_panes = "A2"
    for index, width in enumerate((25, 52, 95), 1):
        review.column_dimensions[get_column_letter(index)].width = width
    for cell in review[1]:
        font = copy(cell.font)
        font.bold = True
        cell.font = font
    expected = {}
    reviewed = set()
    for row_number, original_reg, name in humans:
        reg = registration_number(original_reg)
        if reg in lookup_issues:
            cells, issues = (None,) * 5, [lookup_issues[reg]]
        else:
            cells, issues = atc_cells(codes_by_reg[reg], labels, who_errors, registry_labels)
        for index, value in enumerate(cells, 13):
            if value:
                cell = sheet.cell(row_number, index, value)
                alignment = copy(cell.alignment)
                alignment.wrap_text = True
                alignment.vertical = "top"
                alignment.readingOrder = 1
                cell.alignment = alignment
        max_lines = max((
            sum(max(1, math.ceil(len(line) / 38)) for line in value.splitlines())
            for value in cells if value
        ), default=1)
        if max_lines > 1:
            dimension = sheet.row_dimensions[row_number]
            dimension.height = max(dimension.height or 15, min(409, 15 * max_lines))
        expected[row_number] = cells
        if issues:
            review.append([original_reg, name, "\n".join(issues)])
            cell = review.cell(review.max_row, 3)
            alignment = copy(cell.alignment)
            alignment.wrap_text = True
            alignment.vertical = "top"
            cell.alignment = alignment
            lines = sum(max(1, math.ceil(len(issue) / 87)) for issue in issues)
            review.row_dimensions[review.max_row].height = min(409, 15 * (lines + 1))
            reviewed.add(original_reg)
    review.auto_filter.ref = review.dimensions
    return expected, reviewed


def verify(path, expected, reviewed, original_hash):
    from itertools import zip_longest

    original_file = SOURCE.open("rb")
    result_file = path.open("rb")
    original = load_workbook(original_file, read_only=True)
    result = load_workbook(result_file, read_only=True)
    try:
        input_sheet = original.active
        sheet = result.active
        assert result.sheetnames == [input_sheet.title, "ATC Review"]
        assert sheet.max_row == 5336 and sheet.max_column == 17
        original_rows = input_sheet.iter_rows(values_only=True)
        result_rows = sheet.iter_rows(values_only=True)
        for row_number, (old, new) in enumerate(zip_longest(original_rows, result_rows), 1):
            assert new[:12] == old, f"Changed input values on Excel row {row_number}"
            if row_number == 1:
                assert new[12:] == tuple(f"ATC Level {level}" for level in range(1, 6))
            elif old[11] == VETERINARY:
                assert new[12:] == (None,) * 5
            else:
                assert new[12:] == expected[row_number]
                for length, value in zip(LENGTHS, new[12:]):
                    for pair in value.splitlines() if value else ():
                        code, separator, label = pair.partition(" - ")
                        assert separator and label and len(code) == length and CODE_PATTERN.fullmatch(code)
                if any(not value for value in new[12:]):
                    assert old[0] in reviewed
                if old[0] == "128 27 30679 01":
                    assert [value.split(" - ", 1)[0] for value in new[12:]] == [
                        "G", "G04", "G04C", "G04CB", "G04CB02"
                    ]
        review_ids = [row[0] for row in result["ATC Review"].iter_rows(min_row=2, values_only=True)]
        assert len(review_ids) == len(reviewed) and set(review_ids) == reviewed
        assert sha256(SOURCE.read_bytes()).hexdigest() == original_hash
    finally:
        original.close()
        result.close()
        original_file.close()
        result_file.close()


def get_humans(book):
    humans = []
    flags = Counter()
    for row_number, row in enumerate(book.active.iter_rows(min_row=2, values_only=True), 2):
        flags[row[11]] += 1
        if row[11] == HUMAN:
            humans.append((row_number, row[0], row[1]))
    assert flags == {HUMAN: 4940, VETERINARY: 395}
    assert len({registration_number(reg) for _, reg, _ in humans}) == len(humans)
    return humans


def main():
    CACHE.mkdir(exist_ok=True)
    assert not OUTPUT.exists(), f"Output already exists: {OUTPUT}"
    original_hash = sha256(SOURCE.read_bytes()).hexdigest()
    book = load_workbook(SOURCE)
    humans = get_humans(book)
    recovery_cache = CACHE / "registry.jsonl"
    if recovery_cache.exists():
        pause_registry(max(0, REGISTRY_COOLDOWN - (time() - recovery_cache.stat().st_mtime)))
        recovered_codes = set()
        for line in recovery_cache.read_text(encoding="utf-8").splitlines():
            try:
                _, _, codes, error = json.loads(line)
            except ValueError:
                continue
            if not error:
                recovered_codes.update(codes)
        if recovered_codes:
            get_labels(recovered_codes)
        remaining_wait = max(0, round(next_registry_request - monotonic()))
        if remaining_wait:
            print(f"Registry cooldown remaining: {remaining_wait}s", flush=True)
    ids = registry_ids()
    requests_by_reg = {}
    lookup_issues = {}
    for _, original_reg, _ in humans:
        reg = registration_number(original_reg)
        options = ids.get(reg, set())
        if len(options) == 1:
            requests_by_reg[reg] = [reg, options.pop()]
        elif options:
            lookup_issues[reg] = "Multiple registry records share this registration number"
        else:
            lookup_issues[reg] = "Registration number absent from the registry"
    print(f"Registry registration matches: {len(requests_by_reg)} of {len(humans)}", flush=True)
    codes_by_reg, registry_errors = retrieve(
        requests_by_reg.items(), medicine_codes, "registry.jsonl", 3, 250
    )
    lookup_issues.update({reg: "Registry ATC lookup unresolved" for reg in registry_errors})
    all_codes = {code for codes in codes_by_reg.values() for code in codes}
    labels, who_errors = get_labels(all_codes)
    if not labels or not all_codes or len(registry_errors) > len(humans) // 20:
        raise ValueError("Classification lookups failed broadly. No workbook was written.")
    expected, reviewed = write_workbook(book, humans, codes_by_reg, lookup_issues, labels, who_errors)
    with TemporaryDirectory(dir=OUTPUT.parent) as temporary:
        draft = Path(temporary) / OUTPUT.name
        book.save(draft)
        verify(draft, expected, reviewed, original_hash)
        draft.rename(OUTPUT)
    print(f"Verified output: {OUTPUT}", flush=True)
    print(f"Any ATC: {sum(any(cells) for cells in expected.values())}", flush=True)
    print(f"All five levels with labels: {sum(all(value and ' - ' in value for value in cells) for cells in expected.values())}", flush=True)
    print(f"Review: {len(reviewed)}", flush=True)
    print(f"No registry ATC: {sum(not codes for codes in codes_by_reg.values())}", flush=True)
    print(f"Missing or ambiguous registry match: {len(lookup_issues) - len(registry_errors)}", flush=True)
    print(f"Unresolved registry/WHO lookups: {len(registry_errors)}/{len(who_errors)}", flush=True)


def finalize_from_cache():
    original_hash = sha256(SOURCE.read_bytes()).hexdigest()
    book = load_workbook(SOURCE)
    humans = get_humans(book)
    registry_labels = json.loads((CACHE / "registry_labels.json").read_text(encoding="utf-8"))
    codes_by_reg = {}
    for line in (CACHE / "registry.jsonl").read_text(encoding="utf-8").splitlines():
        try:
            reg, _, value, error = json.loads(line)
        except ValueError:
            continue
        if not error:
            if reg in codes_by_reg and value != codes_by_reg[reg]:
                raise ValueError(f"Registry ATC results changed for {reg}")
            codes_by_reg[reg] = value
    needed = {registration_number(reg) for _, reg, _ in humans}
    assert needed <= codes_by_reg.keys(), f"Missing {len(needed - codes_by_reg.keys())} registry responses"

    labels = {}
    successful_pages = set()
    who_errors = {}
    for line in (CACHE / "who.jsonl").read_text(encoding="utf-8").splitlines():
        try:
            prefix, _, values, error = json.loads(line)
        except ValueError:
            continue
        if error:
            who_errors[prefix] = error
        else:
            successful_pages.add(prefix)
            labels.update(values)
    who_errors = {key: value for key, value in who_errors.items() if key not in successful_pages}
    needed_pages = {code[:5] for codes in codes_by_reg.values() for code in codes if CODE_PATTERN.fullmatch(code)}
    assert needed_pages <= successful_pages | who_errors.keys(), "WHO page retrieval still pending"

    expected, reviewed = write_workbook(book, humans, codes_by_reg, {}, labels, who_errors, registry_labels)
    with TemporaryDirectory(dir=OUTPUT.parent) as temporary:
        draft = Path(temporary) / OUTPUT.name
        book.save(draft)
        verify(draft, expected, reviewed, original_hash)
        draft.replace(OUTPUT)
    print(f"Verified output: {OUTPUT}", flush=True)
    print(f"Any level: {sum(any(cells) for cells in expected.values())}", flush=True)
    print(f"All five levels: {sum(all(cells) for cells in expected.values())}", flush=True)
    print(f"Review: {len(reviewed)}", flush=True)
    print(f"No registry ATC: {sum(not codes for codes in codes_by_reg.values())}", flush=True)
    print(f"WHO page lookup errors: {len(who_errors)}", flush=True)
    reasons = Counter()
    for _, _, reason in book["ATC Review"].iter_rows(min_row=2, values_only=True):
        reasons.update(line.split(":", 1)[0] for line in reason.splitlines())
    for reason, count in reasons.items():
        print(f"{reason}: {count}", flush=True)


if __name__ == "__main__":
    if "--finalize" in sys.argv:
        finalize_from_cache()
    else:
        main()

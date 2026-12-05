import csv
import datetime as dt
import hashlib
import io
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import openpyxl
import pdfplumber
import xlrd

DATE_PATTERNS = [
    "%d/%m/%Y",
    "%d-%m-%Y",
    "%d/%m/%y",
    "%d-%m-%y",
    "%Y-%m-%d",
    "%Y/%m/%d",
    "%d %b %Y",
    "%d-%b-%Y",
    "%d %b %y",
    "%d-%b-%y",
    "%d %B %Y",
    "%d-%B-%Y",
    "%m/%d/%Y",
    "%m-%d-%Y",
]

HEADER_SYNONYMS = {
    "txn_date": [
        "txn date",
        "transaction date",
        "date",
        "tran date",
        "posting date",
        "trans date",
        "txndate",
        "date of transaction",
    ],
    "value_date": ["value date", "val date", "valuedate", "value dt"],
    "narration": [
        "narration",
        "particulars",
        "description",
        "transaction details",
        "details",
        "remarks",
        "transaction remarks",
        "memo",
        "narrative",
        "merchant",
        "merchant name",
        "payee",
        "recipient",
        "activity",
    ],
    "extra_details": [
        "other transaction details",
        "your account",
        "category",
        "tags",
        "notes",
    ],
    "status": ["status", "txn status", "transaction status", "state"],
    "reference": [
        "chq./ref.no.",
        "chq / ref no",
        "ref no./cheque no.",
        "upi ref no.",
        "upi ref no",
        "upi ref",
        "order id",
        "rrn",
        "reference no",
        "ref no",
        "ref",
        "utr",
        "cheque no",
        "chq no",
        "instrument id",
        "transaction id",
        "txn id",
        "reference",
    ],
    "debit": [
        "withdrawal amt.",
        "withdrawal",
        "debit",
        "debit amount",
        "dr",
        "withdrawal (dr)",
        "withdrawals",
        "paid out",
        "debit(inr)",
    ],
    "credit": [
        "deposit amt.",
        "deposit",
        "credit",
        "credit amount",
        "cr",
        "deposit (cr)",
        "deposits",
        "paid in",
        "credit(inr)",
    ],
    "inr_amount": [
        "amount (inr)",
        "amount(inr)",
        "billing amount",
        "billed amount",
        "inr amount",
        "inr amt",
        "amount in inr",
        "local amount",
        "settlement amount",
    ],
    "foreign_amount": [
        "foreign amount",
        "foreign amt",
        "fx amount",
        "original amount",
        "orig amount",
        "forex amt",
    ],
    "currency": [
        "currency",
        "curr",
        "ccy",
        "fx currency",
        "txn currency",
        "orig currency",
    ],
    "amount": ["amount", "txn amount", "transaction amount", "amt"],
    "dr_cr": ["dr/cr", "cr/dr", "type", "d/c", "txn type", "indicator"],
    "balance": [
        "closing balance",
        "balance",
        "running balance",
        "available balance",
        "bal",
        "balance(inr)",
    ],
}

SKIP_NARRATION_PATTERNS = (
    "opening balance",
    "closing balance",
    "brought forward",
    "carried forward",
    "total",
    "grand total",
    "statement summary",
    "page total",
)

UPI_VPA_RE = re.compile(r"\b([a-zA-Z0-9._-]{2,}@[a-zA-Z0-9]{2,})\b")
DATE_LINE_START_RE = re.compile(
    r"^\s*(\d{1,2}[/-]\d{1,2}[/-]\d{2,4}|\d{4}[/-]\d{1,2}[/-]\d{1,2}|\d{1,2}[\s-][A-Za-z]{3}[\s-]\d{2,4})\b"
)
MONEY_TOKEN_RE = re.compile(r"(?:\(?-?[\d,]+\.\d{1,2}\)?(?:\s*(?:CR|DR))?)", re.IGNORECASE)
CURRENCY_CODE_RE = re.compile(
    r"\b(VND|USD|EUR|GBP|AED|SGD|THB|MYR|JPY|IDR|AUD|CAD|CHF|QAR|SAR|KRW|HKD|CNY|INR)\b",
    re.IGNORECASE,
)
FX_PAIR_RE = re.compile(
    r"(?:\b(VND|USD|EUR|GBP|AED|SGD|THB|MYR|JPY|IDR|AUD|CAD|CHF|QAR|SAR|KRW|HKD|CNY)\s*([\d,]+(?:\.\d{1,2})?)|([\d,]+(?:\.\d{1,2})?)\s*(VND|USD|EUR|GBP|AED|SGD|THB|MYR|JPY|IDR|AUD|CAD|CHF|QAR|SAR|KRW|HKD|CNY)\b)",
    re.IGNORECASE,
)

DEFAULT_INR_RATES: Dict[str, float] = {
    "INR": 1.0,
    "VND": 0.00335,
    "USD": 85.0,
    "EUR": 92.0,
    "GBP": 108.0,
    "AED": 23.15,
    "SGD": 63.5,
    "THB": 2.50,
    "MYR": 19.2,
    "JPY": 0.56,
    "IDR": 0.0053,
    "AUD": 55.0,
    "CAD": 61.0,
    "CHF": 96.0,
    "QAR": 23.3,
    "SAR": 22.6,
    "KRW": 0.061,
    "HKD": 10.9,
    "CNY": 11.8,
}


def _clean_cell(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, (dt.datetime, dt.date)):
        return val.strftime("%Y-%m-%d")
    return re.sub(r"\s+", " ", str(val)).strip()


def normalize_date(val: Any) -> Optional[str]:
    if val is None or val == "":
        return None
    if isinstance(val, dt.datetime):
        return val.strftime("%Y-%m-%d")
    if isinstance(val, dt.date):
        return val.strftime("%Y-%m-%d")
    if isinstance(val, (int, float)) and 20000 < val < 80000:
        # Excel serial date
        origin = dt.datetime(1899, 12, 30)
        return (origin + dt.timedelta(days=float(val))).strftime("%Y-%m-%d")

    text = _clean_cell(val)
    if not text:
        return None
    # Strip trailing time if present like "05/12/2026 10:15:00"
    date_part = text.split(" ")[0] if re.match(r"^\d{1,4}[/-]\d{1,2}[/-]\d{1,4}\s+\d{1,2}:", text) else text
    for fmt in DATE_PATTERNS:
        try:
            return dt.datetime.strptime(date_part, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def parse_amount(val: Any) -> Tuple[Optional[float], Optional[str]]:
    """Returns (positive_float_or_None, explicit_dr_cr_hint)."""
    if val is None or val == "":
        return None, None
    if isinstance(val, (int, float)):
        num = float(val)
        if num == 0:
            return 0.0, None
        return abs(num), ("DEBIT" if num < 0 else None)

    raw = _clean_cell(val)
    if not raw or raw in {"-", "--", "NA", "N/A", "nil", "NIL"}:
        return None, None

    hint = None
    upper = raw.upper()
    if re.search(r"\bDR\b", upper) or (raw.startswith("(") and raw.endswith(")")) or raw.startswith("-"):
        hint = "DEBIT"
    elif re.search(r"\bCR\b", upper):
        hint = "CREDIT"

    cleaned = re.sub(r"[^\d.]", "", raw)
    if not cleaned:
        return None, None
    try:
        return round(float(cleaned), 2), hint
    except ValueError:
        return None, None


def _match_header_key(col_name: str) -> Optional[str]:
    norm = re.sub(r"\s+", " ", col_name.lower().strip())
    norm_alnum = re.sub(r"[^a-z0-9]", "", norm)
    for canonical, synonyms in HEADER_SYNONYMS.items():
        for syn in synonyms:
            syn_alnum = re.sub(r"[^a-z0-9]", "", syn)
            if norm == syn or norm_alnum == syn_alnum:
                return canonical
    # Partial fallback checks
    if "date" in norm and "val" in norm:
        return "value_date"
    if "date" in norm and ("txn" in norm or "trans" in norm or norm == "date"):
        return "txn_date"
    if any(k in norm for k in ("narrat", "particul", "descript", "remark")):
        return "narration"
    if any(k in norm for k in ("withdraw", "debit")):
        return "debit"
    if any(k in norm for k in ("deposit", "credit")):
        return "credit"
    if "balance" in norm:
        return "balance"
    if any(k in norm for k in ("ref", "utr", "cheque", "chq")):
        return "reference"
    return None


def _find_header_row(rows: List[List[Any]]) -> Tuple[int, Dict[int, str], List[str]]:
    best_idx = -1
    best_score = 0
    best_mapping: Dict[int, str] = {}
    best_headers: List[str] = []

    for idx, row in enumerate(rows[:40]):
        headers = [_clean_cell(c) for c in row]
        mapping: Dict[int, str] = {}
        seen_keys = set()
        for col_idx, h in enumerate(headers):
            if not h:
                continue
            key = _match_header_key(h)
            if key and key not in seen_keys:
                mapping[col_idx] = key
                seen_keys.add(key)

        has_date = "txn_date" in seen_keys
        has_money = any(k in seen_keys for k in ("debit", "credit", "amount", "inr_amount"))
        has_desc = "narration" in seen_keys
        score = len(mapping) + (3 if has_date else 0) + (3 if has_money else 0) + (2 if has_desc else 0)
        if has_date and has_money and score > best_score:
            best_score = score
            best_idx = idx
            best_mapping = mapping
            best_headers = headers

    return best_idx, best_mapping, best_headers


def extract_narration_intelligence(narration: str, direction: str, explicit_ref: str = "") -> Dict[str, Any]:
    """Pulls out every useful piece of metadata from a bank transaction narration."""
    text = re.sub(r"\s+", " ", narration or "").strip()
    upper = text.upper()

    # 1. UPI ID / VPA
    upi_match = UPI_VPA_RE.search(text)
    upi_id = upi_match.group(1) if upi_match else None

    # 2. Payment Mode detection (both granular & UI category)
    detected_channel = "Other"
    suggested_mode = "Other"
    if "UPI" in upper or upi_id:
        detected_channel = "UPI"
        suggested_mode = "UPI"
    elif any(k in upper for k in ("ATM WDL", "ATM CASH", "CASH WDL", "CASH DEP", "CASH WITHDRAWAL", "SELF CASH", "BY CASH", "TO CASH", "CDM")):
        detected_channel = "Cash / ATM"
        suggested_mode = "Cash"
    elif "NEFT" in upper:
        detected_channel = "NEFT"
        suggested_mode = "Bank Transfer"
    elif "IMPS" in upper:
        detected_channel = "IMPS"
        suggested_mode = "Bank Transfer"
    elif "RTGS" in upper:
        detected_channel = "RTGS"
        suggested_mode = "Bank Transfer"
    elif any(k in upper for k in ("POS ", "POS/", "ECOM", "DEBIT CARD", "CREDIT CARD", "VISA", "MASTERCARD", "RUPAY", "CARD ")):
        detected_channel = "Card"
        suggested_mode = "Card"
    elif any(k in upper for k in ("CHQ", "CHEQUE", "CLG")):
        detected_channel = "Cheque"
        suggested_mode = "Cheque"
    elif any(k in upper for k in ("ACH", "NACH", "ECS", "AUTOPAY", "SI-")):
        detected_channel = "Auto-Debit / NACH"
        suggested_mode = "Bank Transfer"
    elif any(k in upper for k in ("INT.PD", "INTEREST", "CHARGES", "FEE", "SMS CHG")):
        detected_channel = "Bank Charge / Interest"
        suggested_mode = "Bank Transfer"

    # 3. Reference / UTR extraction
    reference_no = explicit_ref.strip() if explicit_ref else ""
    if not reference_no:
        ref_patterns = [
            re.compile(r"\b(?:UPI|IMPS|NEFT|RTGS)[/-](?:DR|CR)?[/-]?(\d{9,18})\b", re.IGNORECASE),
            re.compile(r"\bUTR[:\s/-]*([A-Z0-9]{10,22})\b", re.IGNORECASE),
            re.compile(r"\b(\d{12})\b"),
            re.compile(r"\bCHQ(?:\s*NO)?[:\s./-]*(\d{4,10})\b", re.IGNORECASE),
        ]
        for pat in ref_patterns:
            m = pat.search(text)
            if m:
                reference_no = m.group(1)
                break

    # 4. Payee / Counterparty extraction
    extracted_payee = None
    if "/" in text:
        parts = [p.strip() for p in text.split("/") if p.strip()]
        # Common Indian UPI formats:
        # UPI/DR/4123456789/SWIGGY/YESB/swiggy@ybl/Food
        # UPI/SWIGGY/4123456789/Payment
        skip_tokens = {"UPI", "DR", "CR", "IMPS", "NEFT", "RTGS", "POS", "ACH", "IN", "P2M", "P2A", "MOB", "IB"}
        candidates = []
        for p in parts:
            pu = p.upper()
            if pu in skip_tokens:
                continue
            if re.fullmatch(r"\d{6,}", p):
                continue
            if "@" in p:
                continue
            if re.fullmatch(r"[A-Z]{4,5}", pu) and len(parts) >= 5:
                # Bank short code like HDFC / YESB / SBIN / ICIC
                continue
            candidates.append(p)
        if candidates:
            extracted_payee = candidates[0][:80]
    elif "-" in text:
        parts = [p.strip() for p in text.split("-") if p.strip()]
        skip_tokens = {"UPI", "NEFT", "IMPS", "RTGS", "CR", "DR", "POS", "ACH"}
        for p in parts:
            pu = p.upper()
            if pu in skip_tokens or re.fullmatch(r"\d{6,}", p) or "@" in p:
                continue
            if re.fullmatch(r"[A-Z]{4}0[A-Z0-9]{6}", pu):
                # IFSC code
                continue
            extracted_payee = p[:80]
            break

    if not extracted_payee and upi_id:
        extracted_payee = upi_id.split("@")[0].replace(".", " ").replace("_", " ").title()

    if not extracted_payee:
        cleaned = re.sub(r"\b\d{6,}\b", "", text).strip(" -/:")
        extracted_payee = cleaned[:60] if cleaned else None

    cc_bill_keywords = (
        "CRED CLUB",
        "CRED.CLUB",
        "CREDIT CARD BILL",
        "CC BILL",
        "CC PAYMENT",
        "CARD BILL",
        "CREDIT CARD PAYMENT",
        "AUTO DEBIT CC",
    )
    is_cc_bill_payment = any(k in upper for k in cc_bill_keywords)

    return {
        "upi_id": upi_id,
        "reference_no": reference_no or None,
        "extracted_payee": extracted_payee,
        "detected_mode": detected_channel,
        "suggested_payment_mode": suggested_mode,
        "direction": direction,
        "is_cc_bill_payment": is_cc_bill_payment,
    }


def _extract_fx_from_text(text: str) -> Tuple[Optional[str], Optional[float]]:
    if not text:
        return None, None
    m = FX_PAIR_RE.search(text)
    if m:
        if m.group(1) and m.group(2):
            cur = m.group(1).upper()
            amt, _ = parse_amount(m.group(2))
            return cur, amt
        if m.group(3) and m.group(4):
            cur = m.group(4).upper()
            amt, _ = parse_amount(m.group(3))
            return cur, amt
    cm = CURRENCY_CODE_RE.search(text)
    if cm:
        return cm.group(1).upper(), None
    return None, None


def _resolve_currency_amounts(
    base_amount: float,
    raw_amount_cell: str,
    narration: str,
    currency_col: str,
    inr_amount_val: Optional[float],
    foreign_amount_val: Optional[float],
) -> Tuple[float, str, Optional[float], float]:
    """Returns (inr_amount, original_currency, original_amount, exchange_rate)."""
    cur = (currency_col or "").strip().upper()
    if cur and cur not in DEFAULT_INR_RATES:
        m = CURRENCY_CODE_RE.search(cur)
        cur = m.group(1).upper() if m else ""

    cell_cur, _ = _extract_fx_from_text(raw_amount_cell)
    narr_cur, narr_fx_amt = _extract_fx_from_text(narration)

    if inr_amount_val and inr_amount_val > 0:
        orig_cur = cur or cell_cur or narr_cur or "INR"
        if orig_cur != "INR":
            orig_amt = foreign_amount_val or narr_fx_amt or (base_amount if abs(base_amount - inr_amount_val) > 0.5 else None)
            rate = round(inr_amount_val / orig_amt, 6) if orig_amt and orig_amt > 0 else DEFAULT_INR_RATES.get(orig_cur, 1.0)
            return round(inr_amount_val, 2), orig_cur, orig_amt, rate
        return round(inr_amount_val, 2), "INR", round(inr_amount_val, 2), 1.0

    # No separate INR column: check if the amount itself is in a foreign currency
    explicit_cur = cur or cell_cur
    if explicit_cur and explicit_cur != "INR":
        orig_amt = foreign_amount_val or base_amount
        rate = DEFAULT_INR_RATES.get(explicit_cur, 1.0)
        return round(orig_amt * rate, 2), explicit_cur, round(orig_amt, 2), rate

    if narr_cur and narr_cur != "INR":
        if narr_fx_amt and abs(base_amount - narr_fx_amt) <= max(1.0, narr_fx_amt * 0.01):
            rate = DEFAULT_INR_RATES.get(narr_cur, 1.0)
            return round(base_amount * rate, 2), narr_cur, round(base_amount, 2), rate
        if foreign_amount_val and abs(base_amount - foreign_amount_val) <= 1.0:
            rate = DEFAULT_INR_RATES.get(narr_cur, 1.0)
            return round(base_amount * rate, 2), narr_cur, round(base_amount, 2), rate
        # Narration had foreign amount (e.g. 250000 VND) while statement amount column already holds INR (e.g. 842.50)
        orig_amt = foreign_amount_val or narr_fx_amt
        rate = round(base_amount / orig_amt, 6) if orig_amt and orig_amt > 0 else DEFAULT_INR_RATES.get(narr_cur, 1.0)
        return round(base_amount, 2), narr_cur, orig_amt, rate

    return round(base_amount, 2), "INR", round(base_amount, 2), 1.0


def _rows_to_transactions(rows: List[List[Any]], bank_account_id: int) -> List[Dict[str, Any]]:
    header_idx, col_map, headers = _find_header_row(rows)
    if header_idx == -1:
        raise ValueError(
            "Could not detect bank statement columns (Date, Narration/Description, Debit/Credit/Amount)."
        )

    parsed: List[Dict[str, Any]] = []
    occurrence_counter: Dict[str, int] = {}

    for raw_row in rows[header_idx + 1 :]:
        cells = [_clean_cell(c) for c in raw_row]
        if not any(cells):
            continue

        def get_col(key: str) -> str:
            idx = next((i for i, k in col_map.items() if k == key), None)
            if idx is None or idx >= len(cells):
                return ""
            return cells[idx]

        raw_date = get_col("txn_date")
        txn_date = normalize_date(raw_date)
        if not txn_date:
            # Handle wrapped multi-line narration row in Excel/CSV/PDF tables
            extra_text = " ".join(c for c in cells if c).strip()
            if parsed and extra_text and not any(skip in extra_text.lower() for skip in SKIP_NARRATION_PATTERNS):
                parsed[-1]["raw_narration"] = f"{parsed[-1]['raw_narration']} {extra_text}".strip()
                intel = extract_narration_intelligence(
                    parsed[-1]["raw_narration"],
                    parsed[-1]["direction"],
                    parsed[-1]["reference_no"] or "",
                )
                parsed[-1].update(intel)
            continue

        status_text = get_col("status").upper()
        if status_text and any(bad in status_text for bad in ("FAIL", "CANCEL", "DECLIN", "EXPIRED", "PEND", "REVERSED")):
            continue

        narration = get_col("narration")
        extra_detail = get_col("extra_details")
        if extra_detail and extra_detail not in narration:
            narration = f"{narration} | {extra_detail}".strip(" |")
        if not narration:
            # Fallback: combine unmapped text cells
            mapped_indices = set(col_map.keys())
            unmapped = [cells[i] for i in range(len(cells)) if i not in mapped_indices and cells[i]]
            narration = " ".join(unmapped) if unmapped else "Bank Transaction"

        narration_lower = narration.lower()
        if any(narration_lower == skip or narration_lower.startswith(skip + " ") for skip in SKIP_NARRATION_PATTERNS):
            continue

        debit_raw = get_col("debit")
        credit_raw = get_col("credit")
        amount_raw = get_col("amount")
        inr_raw = get_col("inr_amount")
        debit_val, _ = parse_amount(debit_raw)
        credit_val, _ = parse_amount(credit_raw)
        amount_val, amt_hint = parse_amount(amount_raw)
        inr_val, inr_hint = parse_amount(inr_raw)
        foreign_val, _ = parse_amount(get_col("foreign_amount"))
        currency_col = get_col("currency")
        dr_cr_text = get_col("dr_cr").upper()
        balance_val, _ = parse_amount(get_col("balance"))

        direction = None
        amount = None
        raw_amount_cell = ""

        if debit_val and debit_val > 0:
            direction = "DEBIT"
            amount = debit_val
            raw_amount_cell = debit_raw
        elif credit_val and credit_val > 0:
            direction = "CREDIT"
            amount = credit_val
            raw_amount_cell = credit_raw
        elif inr_val and inr_val > 0 and not amount_val:
            amount = inr_val
            raw_amount_cell = inr_raw
            if "CR" in dr_cr_text or "CREDIT" in dr_cr_text or "DEP" in dr_cr_text or inr_hint == "CREDIT":
                direction = "CREDIT"
            else:
                direction = "DEBIT"
        elif amount_val and amount_val > 0:
            amount = amount_val
            raw_amount_cell = amount_raw
            if "CR" in dr_cr_text or "CREDIT" in dr_cr_text or "DEP" in dr_cr_text or amt_hint == "CREDIT":
                direction = "CREDIT"
            elif "DR" in dr_cr_text or "DEBIT" in dr_cr_text or "WD" in dr_cr_text or amt_hint == "DEBIT":
                direction = "DEBIT"
            else:
                direction = "DEBIT"

        if not amount or amount <= 0 or not direction:
            continue

        final_inr, orig_cur, orig_amt, fx_rate = _resolve_currency_amounts(
            amount, raw_amount_cell, narration, currency_col, inr_val, foreign_val
        )
        amount = final_inr

        value_date = normalize_date(get_col("value_date"))
        explicit_ref = get_col("reference")
        intel = extract_narration_intelligence(narration, direction, explicit_ref)

        extra_metadata: Dict[str, Any] = {}
        for idx, cell_val in enumerate(cells):
            if cell_val:
                col_label = headers[idx] if idx < len(headers) and headers[idx] else f"col_{idx + 1}"
                extra_metadata[col_label] = cell_val

        base_sig = "|".join(
            [
                str(bank_account_id),
                txn_date,
                direction,
                f"{amount:.2f}",
                (intel["reference_no"] or re.sub(r"\s+", " ", narration.lower()))[:120],
            ]
        )
        occurrence_counter[base_sig] = occurrence_counter.get(base_sig, 0) + 1
        dedup_hash = hashlib.sha256(f"{base_sig}#{occurrence_counter[base_sig]}".encode("utf-8")).hexdigest()

        parsed.append(
            {
                "txn_date": txn_date,
                "value_date": value_date,
                "raw_narration": narration,
                "direction": direction,
                "amount": round(amount, 2),
                "original_currency": orig_cur,
                "original_amount": round(orig_amt, 2) if orig_amt is not None else None,
                "exchange_rate": fx_rate,
                "closing_balance": balance_val,
                "reference_no": intel["reference_no"],
                "upi_id": intel["upi_id"],
                "extracted_payee": intel["extracted_payee"],
                "detected_mode": intel["detected_mode"],
                "suggested_payment_mode": intel["suggested_payment_mode"],
                "is_cc_bill_payment": intel["is_cc_bill_payment"],
                "extra_metadata_json": json.dumps(extra_metadata, ensure_ascii=False),
                "dedup_hash": dedup_hash,
            }
        )

    return parsed


def _parse_csv_bytes(content: bytes, bank_account_id: int) -> List[Dict[str, Any]]:
    text = None
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            text = content.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise ValueError("Unable to decode CSV file encoding.")

    sample = text[:4096]
    delimiter = ","
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        delimiter = dialect.delimiter
    except csv.Error:
        pass

    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    rows = [row for row in reader]
    return _rows_to_transactions(rows, bank_account_id)


def _parse_xlsx_bytes(content: bytes, bank_account_id: int) -> List[Dict[str, Any]]:
    wb = openpyxl.load_workbook(io.BytesIO(content), data_only=True, read_only=True)
    last_error = None
    for sheet in wb.worksheets:
        rows = [list(r) for r in sheet.iter_rows(values_only=True)]
        if not rows:
            continue
        try:
            txns = _rows_to_transactions(rows, bank_account_id)
            if txns:
                return txns
        except ValueError as exc:
            last_error = exc
    raise ValueError(str(last_error or "No transactions found in Excel workbook."))


def _parse_xls_bytes(content: bytes, bank_account_id: int) -> List[Dict[str, Any]]:
    wb = xlrd.open_workbook(file_contents=content)
    last_error = None
    for sheet in wb.sheets():
        rows = []
        for r in range(sheet.nrows):
            row_vals = []
            for c in range(sheet.ncols):
                cell = sheet.cell(r, c)
                if cell.ctype == xlrd.XL_CELL_DATE:
                    dt_tuple = xlrd.xldate_as_tuple(cell.value, wb.datemode)
                    row_vals.append(dt.datetime(*dt_tuple).strftime("%Y-%m-%d"))
                else:
                    row_vals.append(cell.value)
            rows.append(row_vals)
        try:
            txns = _rows_to_transactions(rows, bank_account_id)
            if txns:
                return txns
        except ValueError as exc:
            last_error = exc
    raise ValueError(str(last_error or "No transactions found in .xls workbook."))


def _parse_pdf_text_lines(
    lines: List[str], bank_account_id: int, account_kind: str = "bank_account"
) -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []
    current: Optional[Dict[str, Any]] = None

    for line in lines:
        clean = re.sub(r"\s+", " ", line).strip()
        if not clean:
            continue
        date_match = DATE_LINE_START_RE.match(clean)
        if date_match:
            if current:
                records.append(current)
            date_str = date_match.group(1)
            rest = clean[date_match.end() :].strip()
            current = {"date_raw": date_str, "rest": rest, "lines": [clean]}
        elif current:
            if any(skip in clean.lower() for skip in SKIP_NARRATION_PATTERNS):
                continue
            current["rest"] = f"{current['rest']} {clean}".strip()
            current["lines"].append(clean)

    if current:
        records.append(current)

    parsed: List[Dict[str, Any]] = []
    occurrence_counter: Dict[str, int] = {}

    for rec in records:
        txn_date = normalize_date(rec["date_raw"])
        if not txn_date:
            continue
        rest = rec["rest"]
        fx_cur, fx_amt = _extract_fx_from_text(rest)
        money_matches = list(MONEY_TOKEN_RE.finditer(rest))

        if not money_matches and not fx_amt:
            continue

        closing_balance = None
        amount = None
        direction = "DEBIT"
        orig_cur = fx_cur or "INR"
        orig_amt = fx_amt
        fx_rate = 1.0

        # If line has a foreign currency token like "250,000 VND" or "250,000.00 VND"
        if fx_cur and fx_cur != "INR" and fx_amt:
            # Look for a separate trailing INR billing number after the FX pair
            fx_match = FX_PAIR_RE.search(rest)
            after_fx = rest[fx_match.end() :] if fx_match else ""
            inr_matches = list(MONEY_TOKEN_RE.finditer(after_fx))
            if inr_matches:
                inr_val, inr_hint = parse_amount(inr_matches[-1].group(0))
                if inr_val and inr_val > 0:
                    amount = inr_val
                    direction = inr_hint or direction
                    fx_rate = round(amount / fx_amt, 6)
            if amount is None:
                # Only FX amount printed (e.g. VND without INR column) -> convert via default rate
                fx_rate = DEFAULT_INR_RATES.get(fx_cur, 1.0)
                amount = round(fx_amt * fx_rate, 2)
                if re.search(r"\bCR\b", rest.upper()):
                    direction = "CREDIT"
            narration_end = fx_match.start() if fx_match else len(rest)
            narration = rest[:narration_end].strip(" -|") or "Card Transaction"
        else:
            tail_tokens = money_matches[-3:] if len(money_matches) >= 3 else money_matches[-2:]
            if len(money_matches) == 1:
                tail_tokens = money_matches[-1:]

            amounts = []
            for m in tail_tokens:
                amt, hint = parse_amount(m.group(0))
                if amt is not None:
                    amounts.append((amt, hint, m.start()))

            if not amounts:
                continue

            narration_end = amounts[0][2]
            narration = rest[:narration_end].strip(" -|") or "Bank Transaction"

            if len(amounts) >= 2 and account_kind != "credit_card":
                closing_balance = amounts[-1][0]
                amount = amounts[-2][0]
                hint = amounts[-2][1]
                if hint:
                    direction = hint
                elif any(k in narration.upper() for k in (" CR ", "CR/", "CREDIT", "DEPOSIT", "SALARY", "REFUND")):
                    direction = "CREDIT"
            else:
                # Credit card lines usually have no running balance; last numeric token is the billed amount
                chosen = amounts[-1]
                amount = chosen[0]
                if chosen[1]:
                    direction = chosen[1]
                elif any(k in narration.upper() for k in (" CR ", "CR/", "CREDIT", "REFUND", "PAYMENT RECEIVED")):
                    direction = "CREDIT"
            orig_cur = "INR"
            orig_amt = amount
            fx_rate = 1.0

        if not amount or amount <= 0:
            continue

        intel = extract_narration_intelligence(narration, direction)
        base_sig = "|".join(
            [
                str(bank_account_id),
                txn_date,
                direction,
                f"{amount:.2f}",
                (intel["reference_no"] or narration.lower())[:120],
            ]
        )
        occurrence_counter[base_sig] = occurrence_counter.get(base_sig, 0) + 1
        dedup_hash = hashlib.sha256(f"{base_sig}#{occurrence_counter[base_sig]}".encode("utf-8")).hexdigest()

        parsed.append(
            {
                "txn_date": txn_date,
                "value_date": None,
                "raw_narration": narration,
                "direction": direction,
                "amount": round(amount, 2),
                "original_currency": orig_cur,
                "original_amount": round(orig_amt, 2) if orig_amt is not None else None,
                "exchange_rate": fx_rate,
                "closing_balance": closing_balance,
                "reference_no": intel["reference_no"],
                "upi_id": intel["upi_id"],
                "extracted_payee": intel["extracted_payee"],
                "detected_mode": intel["detected_mode"],
                "suggested_payment_mode": intel["suggested_payment_mode"],
                "is_cc_bill_payment": intel["is_cc_bill_payment"],
                "extra_metadata_json": json.dumps({"raw_pdf_line": " ".join(rec["lines"])}, ensure_ascii=False),
                "dedup_hash": dedup_hash,
            }
        )
    return parsed


def _parse_pdf_bytes(
    content: bytes, bank_account_id: int, account_kind: str = "bank_account"
) -> List[Dict[str, Any]]:
    table_rows: List[List[Any]] = []
    text_lines: List[str] = []

    with pdfplumber.open(io.BytesIO(content)) as pdf:
        for page in pdf.pages:
            tables = page.extract_tables() or []
            for table in tables:
                for row in table:
                    if row and any(c and str(c).strip() for c in row):
                        table_rows.append(row)
            page_text = page.extract_text() or ""
            if page_text:
                text_lines.extend(page_text.splitlines())

    if table_rows:
        try:
            txns = _rows_to_transactions(table_rows, bank_account_id)
            if txns:
                return txns
        except ValueError:
            pass

    txns = _parse_pdf_text_lines(text_lines, bank_account_id, account_kind=account_kind)
    if txns:
        return txns
    raise ValueError(
        "Could not extract transactions from PDF. If this PDF is a scanned image, please export CSV or Excel from your netbanking portal."
    )


def detect_emi_details(narration: str, account_kind: str = "bank_account") -> Dict[str, Optional[str]]:
    """Detect Credit Card EMI components (Principal, Interest/Extra, Tax, Charges) & installment plan."""
    text = re.sub(r"\s+", " ", narration or "").strip()
    upper = text.upper()
    if not text:
        return {"emi_component": None, "emi_plan": None, "auto_expense_type": None, "auto_description": None}

    inst_match = re.search(
        r"\b(?:INST(?:ALL?MENT)?|EMI)?\s*[-:#]?\s*(\d{1,2})\s*(?:/|OF)\s*(\d{1,2})\b",
        upper,
    )
    plan_label = f"EMI {inst_match.group(1)}/{inst_match.group(2)}" if inst_match else None

    is_emi_ctx = bool(
        re.search(r"\b(SMARTEMI|INSTANT\s*EMI|FLEXIPAY|MERCHANT\s*EMI|OFFUS\s*EMI|IPAY\s*EMI|EASYEMI|LOAN\s*ON\s*CARD|EMI)\b", upper)
    )

    # 1. TAX (GST / IGST / CGST / SGST on EMI, Interest, Markup or Card Fee)
    is_tax = bool(
        re.search(
            r"\b(IGST|CGST|SGST|UTGST|SERVICE\s*TAX)\b"
            r"|\bGST\s*(?:@|ON\b|CHARGES?|AMOUNT|FEE)"
            r"|\bON\s+(?:EMI|INT(?:EREST)?|MARKUP|FEE)\b.*\bGST\b"
            r"|\bTAX\s+ON\s+(?:EMI|INTEREST)\b",
            upper,
        )
    )
    if is_tax and (account_kind == "credit_card" or is_emi_ctx or any(k in upper for k in ("IGST", "CGST", "SGST", "INTEREST", "MARKUP", "FEE"))):
        return {
            "emi_component": "tax",
            "emi_plan": plan_label or "GST / IGST",
            "auto_expense_type": "Taxes / GST / Compliance",
            "auto_description": f"Tax / GST on Card EMI — {text[:70]}",
        }

    # 2. EXTRA / EMI INTEREST
    is_interest = bool(
        re.search(
            r"\b(?:INT(?:EREST)?\s*(?:AMT|AMOUNT|COMPONENT|CHARGES?|ON\s*EMI)|FINANCE\s*CHARGES?)\b"
            r"|(?:SMARTEMI|INSTANT\s*EMI|FLEXIPAY|MERCHANT\s*EMI|LOAN\s*ON\s*CARD|EMI)\b.*\bINT(?:EREST)?\b",
            upper,
        )
        and "INT'L" not in upper
        and "INTL " not in upper
    )
    if is_interest:
        return {
            "emi_component": "interest",
            "emi_plan": plan_label or "EMI Interest",
            "auto_expense_type": "EMI Interest / Extra",
            "auto_description": f"EMI Extra / Interest ({plan_label or 'Card'}) — {text[:65]}",
        }

    # 3. PRINCIPAL
    is_principal = bool(
        re.search(
            r"\b(?:PRIN(?:CIPAL)?\s*(?:AMT|AMOUNT|COMPONENT)?)\b"
            r"|(?:SMARTEMI|INSTANT\s*EMI|FLEXIPAY|MERCHANT\s*EMI|OFFUS\s*EMI|IPAY\s*EMI|EASYEMI|LOAN\s*ON\s*CARD)\b"
            r"|\bEMI\b.*\b(?:INSTALLMENT|INSTALMENT|DEBIT|PRINCIPAL|REPAYMENT)\b",
            upper,
        )
        or (is_emi_ctx and inst_match is not None)
    )
    if is_principal and (account_kind == "credit_card" or is_emi_ctx):
        return {
            "emi_component": "principal",
            "emi_plan": plan_label or "EMI Principal",
            "auto_expense_type": "EMI Principal Repayment",
            "auto_description": f"EMI Principal ({plan_label or 'Card EMI'}) — {text[:65]}",
        }

    # 4. CARD CHARGES & FEES
    is_charge = bool(
        re.search(
            r"\b(LATE\s*PAYMENT\s*FEE|OVERLIMIT\s*FEE|CONVERSION\s*FEE|PROCESSING\s*FEE|FORECLOSURE\s*FEE|PRECLOSURE\s*FEE|"
            r"ANNUAL\s*FEE|RENEWAL\s*FEE|JOINING\s*FEE|MARKUP\s*FEE|FOREX\s*MARKUP|CURRENCY\s*CONVERSION\s*FEE|"
            r"CASH\s*ADVANCE\s*FEE|FUEL\s*SURCHARGE|RAILWAY\s*SURCHARGE|PENALTY\s*CHARGES?|CARD\s*CHARGES?)\b",
            upper,
        )
    )
    if is_charge:
        return {
            "emi_component": "charges",
            "emi_plan": "Card Fee / Charge",
            "auto_expense_type": "Bank Charges & Interest",
            "auto_description": f"Card Fee / Charge — {text[:70]}",
        }

    return {"emi_component": None, "emi_plan": None, "auto_expense_type": None, "auto_description": None}


def parse_bank_statement(
    filename: str, content: bytes, bank_account_id: int, account_kind: str = "bank_account"
) -> Tuple[str, List[Dict[str, Any]]]:
    ext = Path(filename).suffix.lower().lstrip(".")
    if ext == "csv":
        ftype, txns = "csv", _parse_csv_bytes(content, bank_account_id)
    elif ext in ("xlsx", "xlsm"):
        ftype, txns = "xlsx", _parse_xlsx_bytes(content, bank_account_id)
    elif ext == "xls":
        ftype, txns = "xls", _parse_xls_bytes(content, bank_account_id)
    elif ext == "pdf":
        ftype, txns = "pdf", _parse_pdf_bytes(content, bank_account_id, account_kind=account_kind)
    else:
        raise ValueError(f"Unsupported file type '.{ext}'. Please upload CSV, XLSX, XLS, or PDF.")

    for t in txns:
        emi = detect_emi_details(t.get("raw_narration", ""), account_kind)
        t["emi_component"] = emi["emi_component"]
        t["emi_plan"] = emi["emi_plan"]
        t["auto_expense_type"] = emi["auto_expense_type"]
        t["auto_description"] = emi["auto_description"]
    return ftype, txns


PROVIDER_ALIASES = [
    ("HDFC", ("HDFC",)),
    ("ICICI", ("ICICI",)),
    ("SBI", ("SBI", "STATE BANK")),
    ("Axis", ("AXIS",)),
    ("Kotak", ("KOTAK",)),
    ("IDFC", ("IDFC",)),
    ("Yes Bank", ("YES BANK", "YESB")),
    ("IndusInd", ("INDUSIND",)),
    ("Amex", ("AMEX", "AMERICAN EXPRESS")),
    ("RBL", ("RBL",)),
    ("HSBC", ("HSBC",)),
    ("Standard Chartered", ("STANDARD CHARTERED", "SCB")),
    ("OneCard", ("ONECARD", "ONE CARD")),
    ("Federal", ("FEDERAL",)),
    ("AU Bank", ("AU BANK", "AU SMALL FINANCE")),
    ("Paytm", ("PAYTM",)),
    ("CRED", ("CRED",)),
]

CARD_PRODUCT_HINTS = (
    "REGALIA",
    "MILLENNIA",
    "INFINIA",
    "DINERS",
    "SAPPHIRO",
    "RUBYX",
    "CORAL",
    "AMAZON PAY ICICI",
    "MAGNUS",
    "FLIPKART AXIS",
    "ACE AXIS",
    "SIMPLYCLICK",
    "SIMPLYSAVE",
    "TATANEW",
    "TATA NEU",
    "MONEYBACK",
    "ONECARD",
    "AMEX",
    "AMERICAN EXPRESS",
)


def _extract_preview_lines(filename: str, content: bytes) -> Tuple[List[str], List[str]]:
    """Returns (metadata_and_header_lines, detected_column_headers)."""
    ext = Path(filename).suffix.lower().lstrip(".")
    rows: List[List[Any]] = []
    text_lines: List[str] = []

    try:
        if ext == "csv":
            for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
                try:
                    text = content.decode(enc)
                    rows = list(csv.reader(io.StringIO(text)))[:40]
                    break
                except UnicodeDecodeError:
                    continue
        elif ext in ("xlsx", "xlsm"):
            wb = openpyxl.load_workbook(io.BytesIO(content), data_only=True, read_only=True)
            sheet = wb.worksheets[0]
            rows = [list(r) for _, r in zip(range(40), sheet.iter_rows(values_only=True))]
        elif ext == "xls":
            wb = xlrd.open_workbook(file_contents=content)
            sheet = wb.sheet_by_index(0)
            rows = [[sheet.cell_value(r, c) for c in range(sheet.ncols)] for r in range(min(40, sheet.nrows))]
        elif ext == "pdf":
            with pdfplumber.open(io.BytesIO(content)) as pdf:
                for page in pdf.pages[:2]:
                    txt = page.extract_text() or ""
                    text_lines.extend(txt.splitlines()[:35])
                    for tbl in (page.extract_tables() or [])[:2]:
                        rows.extend(tbl[:20])
    except Exception:
        pass

    if rows:
        header_idx, _, headers = _find_header_row(rows)
        if header_idx != -1:
            meta_rows = [" ".join(_clean_cell(c) for c in r if _clean_cell(c)) for r in rows[: header_idx + 1]]
            return [m for m in meta_rows if m], [h for h in headers if h]
        raw_lines = [" ".join(_clean_cell(c) for c in r if _clean_cell(c)) for r in rows[:15]]
        return [l for l in raw_lines if l], []

    return text_lines[:25], []


def detect_statement_source_signals(filename: str, content: bytes) -> Dict[str, Any]:
    """Inspects filename, header metadata, and columns to identify Bank / Card / Paytm / CRED."""
    meta_lines, col_headers = _extract_preview_lines(filename, content)
    fname_clean = re.sub(r"[_.-]+", " ", Path(filename).stem)
    combined_meta = " | ".join([fname_clean] + meta_lines + col_headers)
    upper_meta = combined_meta.upper()
    upper_cols = " | ".join(col_headers).upper()
    upper_fname = fname_clean.upper()

    # 1. Extract last-4 digits from masked numbers, headers, or filename
    last4_candidates: List[str] = []
    last4_patterns = [
        re.compile(r"(?:ACCOUNT|ACCT|CARD|A/C)\s*(?:NO\.?|NUMBER|#)?\s*[:\-]?\s*[X*\-\s]{0,16}(\d{4})\b", re.IGNORECASE),
        re.compile(r"(?:XXXX|X{4,}|\*{4,})[\s\-]*(\d{4})\b", re.IGNORECASE),
        re.compile(r"ENDING\s*(?:IN|WITH)?\s*[:\-]?\s*(\d{4})\b", re.IGNORECASE),
        re.compile(r"\b[A-Z]+\s*-\s*(\d{4})\b"),
    ]
    for pat in last4_patterns:
        for m in pat.finditer(combined_meta):
            d = m.group(1)
            if d not in last4_candidates and not (2015 <= int(d) <= 2035):
                last4_candidates.append(d)

    # Filename trailing 4 digits (avoid years like 2025/2026)
    for m in re.finditer(r"(?:^|\D)(\d{4})(?:\D|$)", fname_clean):
        d = m.group(1)
        if d not in last4_candidates and not (2015 <= int(d) <= 2035):
            last4_candidates.append(d)

    # 2. Detect Bank / App Provider
    detected_provider = ""
    for canonical, aliases in PROVIDER_ALIASES:
        if any(a in upper_meta for a in aliases):
            detected_provider = canonical
            break

    # 3. Detect Source Kind (paytm / cred / credit_card / bank_account)
    detected_kind = "bank_account"
    kind_reason = "Detected standard bank statement structure"

    if (
        "PAYTM" in upper_fname
        or "PAYTM" in upper_meta
        or ("UPI REF NO" in upper_cols and "OTHER TRANSACTION DETAILS" in upper_cols)
    ):
        detected_kind = "paytm"
        detected_provider = detected_provider or "Paytm"
        kind_reason = "Detected Paytm statement format"
    elif "CRED" in upper_fname or "CRED STATEMENT" in upper_meta or "CRED PAY" in upper_meta:
        detected_kind = "cred"
        detected_provider = detected_provider or "CRED"
        kind_reason = "Detected CRED statement format"
    elif (
        "CREDIT CARD" in upper_meta
        or "CARD STATEMENT" in upper_meta
        or "CARD NO" in upper_meta
        or "TOTAL AMOUNT DUE" in upper_meta
        or "MINIMUM AMOUNT DUE" in upper_meta
        or "CREDIT LIMIT" in upper_meta
        or any(p in upper_meta for p in CARD_PRODUCT_HINTS)
        or ("MERCHANT" in upper_cols and "CLOSING BALANCE" not in upper_cols)
    ):
        detected_kind = "credit_card"
        kind_reason = "Detected Credit Card statement indicators"
    elif any(k in upper_meta for k in ("SAVINGS", "CURRENT ACCOUNT", "IFSC", "ACCOUNT NO", "WITHDRAWAL", "CLOSING BALANCE")):
        detected_kind = "bank_account"
        kind_reason = "Detected Bank Account statement indicators"

    # Build clean suggested name if auto-creating
    last4 = last4_candidates[0] if last4_candidates else None
    if detected_kind == "paytm":
        suggested_name = "Paytm App"
    elif detected_kind == "cred":
        suggested_name = "CRED App"
    elif detected_kind == "credit_card":
        base = detected_provider or "Credit"
        product = next((p.title() for p in CARD_PRODUCT_HINTS if p in upper_meta and p not in (base.upper(),)), "")
        label = f"{base} {product} Card".replace("  ", " ").strip()
        if "CARD" not in label.upper():
            label += " Credit Card"
        suggested_name = f"{label} ••••{last4}" if last4 else label
    else:
        base = detected_provider or "Bank"
        suggested_name = f"{base} Bank ••••{last4}" if last4 else f"{base} Bank Account"

    return {
        "detected_kind": detected_kind,
        "detected_provider": detected_provider or ("Paytm" if detected_kind == "paytm" else "CRED" if detected_kind == "cred" else "Bank"),
        "last4_candidates": last4_candidates,
        "primary_last4": last4,
        "suggested_name": suggested_name,
        "kind_reason": kind_reason,
        "combined_meta": combined_meta[:500],
    }

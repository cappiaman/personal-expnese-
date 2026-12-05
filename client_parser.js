/* AccountsFlow Client-Side Engine (CSV / Excel / PDF Statement Parser, AI Source Detector, FX->INR Converter, CA Excel & PDF Exporter)
 * Runs 100% in the browser so Hostinger Shared Hosting (PHP + SQLite) needs zero Python server.
 */
(function (global) {
  'use strict';

  const DEFAULT_INR_RATES = {
    INR: 1.0,
    VND: 0.00335,
    USD: 84.5,
    EUR: 91.0,
    GBP: 107.0,
    AED: 23.0,
    SGD: 63.0,
    THB: 2.45,
    MYR: 19.0,
    JPY: 0.56,
    AUD: 55.0,
    CAD: 61.0,
  };

  const BANK_BRAND_MAP = {
    hdfc: 'HDFC',
    icici: 'ICICI',
    sbi: 'SBI',
    'state bank': 'SBI',
    axis: 'Axis',
    kotak: 'Kotak',
    'yes bank': 'Yes Bank',
    yesbank: 'Yes Bank',
    indusind: 'IndusInd',
    idfc: 'IDFC First',
    federal: 'Federal Bank',
    rbl: 'RBL',
    amex: 'Amex',
    'american express': 'Amex',
    citi: 'Citi',
    hsbc: 'HSBC',
    'standard chartered': 'Standard Chartered',
    scb: 'Standard Chartered',
    onecard: 'OneCard',
    aubank: 'AU Bank',
    'au small': 'AU Bank',
    paytm: 'Paytm',
    cred: 'CRED',
  };

  const MONTH_MAP = {
    jan: '01', january: '01',
    feb: '02', february: '02',
    mar: '03', march: '03',
    apr: '04', april: '04',
    may: '05',
    jun: '06', june: '06',
    jul: '07', july: '07',
    aug: '08', august: '08',
    sep: '09', sept: '09', september: '09',
    oct: '10', october: '10',
    nov: '11', november: '11',
    dec: '12', december: '12',
  };

  function bucketLabel(cls) {
    if (cls === 'company_expense' || cls === 'business') return 'Paid for Company Expense';
    if (cls === 'brother_advance') return 'Gave Brother for Company Expense';
    if (cls === 'personal') return 'Personal Expense';
    if (cls === 'transfer') return 'CC Bill / Self Transfer / Income';
    return cls || 'Untagged';
  }

  function normalizeBucketClient(raw) {
    const t = String(raw || '').trim().toLowerCase();
    if (!t) return '';
    if (t.includes('brother')) return 'brother_advance';
    if (t.includes('personal')) return 'personal';
    if (t.includes('transfer') || t.includes('contra') || t.includes('income')) return 'transfer';
    if (t.includes('company') || t.includes('business')) return 'company_expense';
    return '';
  }

  async function sha256Hex(arrayBuffer) {
    if (global.crypto && global.crypto.subtle) {
      const digest = await global.crypto.subtle.digest('SHA-256', arrayBuffer);
      return Array.from(new Uint8Array(digest))
        .map((b) => b.toString(16).padStart(2, '0'))
        .join('');
    }
    return '';
  }

  function arrayBufferToBase64(arrayBuffer) {
    if (!arrayBuffer || arrayBuffer.byteLength > 4 * 1024 * 1024) return '';
    const bytes = new Uint8Array(arrayBuffer);
    let binary = '';
    const chunk = 0x8000;
    for (let i = 0; i < bytes.length; i += chunk) {
      binary += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
    }
    return btoa(binary);
  }

  function parseDateISO(val) {
    if (val === null || val === undefined || val === '') return null;
    if (typeof val === 'number' && val > 25000 && val < 70000) {
      const epoch = new Date(Date.UTC(1899, 11, 30));
      const d = new Date(epoch.getTime() + Math.round(val) * 86400000);
      return d.toISOString().slice(0, 10);
    }
    const s = String(val).trim().replace(/\s+/g, ' ');
    if (!s || s === '-' || s.toLowerCase() === 'nan') return null;
    const clean = s.split(' ')[0].replace(/,$/, '');

    // YYYY-MM-DD or YYYY/MM/DD
    let m = /^(\d{4})[-/](\d{1,2})[-/](\d{1,2})$/.exec(clean);
    if (m) {
      return `${m[1]}-${m[2].padStart(2, '0')}-${m[3].padStart(2, '0')}`;
    }
    // DD-MM-YYYY or DD/MM/YYYY or DD.MM.YYYY
    m = /^(\d{1,2})[-/.](\d{1,2})[-/.](\d{2,4})$/.exec(clean);
    if (m) {
      let yr = m[3];
      if (yr.length === 2) yr = Number(yr) > 70 ? `19${yr}` : `20${yr}`;
      const mo = Number(m[2]);
      const dy = Number(m[1]);
      if (mo >= 1 && mo <= 12 && dy >= 1 && dy <= 31) {
        return `${yr}-${String(mo).padStart(2, '0')}-${String(dy).padStart(2, '0')}`;
      }
    }
    // DD Mon YYYY or DD-Mon-YY
    m = /^(\d{1,2})[\s-]+([a-zA-Z]{3,9})[\s,-]+(\d{2,4})/.exec(s);
    if (m) {
      const mo = MONTH_MAP[m[2].toLowerCase()];
      if (mo) {
        let yr = m[3];
        if (yr.length === 2) yr = Number(yr) > 70 ? `19${yr}` : `20${yr}`;
        return `${yr}-${mo}-${m[1].padStart(2, '0')}`;
      }
    }
    const parsed = Date.parse(s);
    if (!Number.isNaN(parsed)) {
      const d = new Date(parsed);
      if (d.getFullYear() >= 2000 && d.getFullYear() <= 2099) {
        return d.toISOString().slice(0, 10);
      }
    }
    return null;
  }

  function cleanNumber(val) {
    if (val === null || val === undefined) return null;
    if (typeof val === 'number') return Number.isFinite(val) ? val : null;
    let s = String(val).trim();
    if (!s || s === '-' || s === '--' || s.toLowerCase() === 'nan' || s.toLowerCase() === 'null') {
      return null;
    }
    let neg = false;
    if (s.startsWith('(') && s.endsWith(')')) {
      neg = true;
      s = s.slice(1, -1);
    }
    s = s.replace(/(?:INR|RS\.?|₹|\$|VND|USD|EUR|GBP|AED|SGD|THB|CR\.?|DR\.?)/gi, '').trim();
    s = s.replace(/,/g, '').replace(/\s+/g, '');
    if (!s || !/^-?\d+(\.\d+)?$/.test(s)) return null;
    const n = parseFloat(s);
    if (!Number.isFinite(n)) return null;
    return neg ? -Math.abs(n) : n;
  }

  function extractCurrencyAndAmount(val, fallbackCurrency) {
    if (val === null || val === undefined || val === '') return { amt: null, cur: fallbackCurrency || null };
    const s = String(val).trim();
    const curMatch = /\b(VND|USD|EUR|GBP|AED|SGD|THB|MYR|JPY|AUD|CAD|INR)\b/i.exec(s);
    const cur = curMatch ? curMatch[1].toUpperCase() : (fallbackCurrency || null);
    return { amt: cleanNumber(s), cur };
  }

  function resolveFxFields(rawAmount, explicitCurrency, explicitOrigAmt, explicitInrAmt, narration, headerText) {
    const nar = String(narration || '');
    const hdr = String(headerText || '');
    let cur = (explicitCurrency || '').trim().toUpperCase();
    if (cur === 'RS' || cur === '₹') cur = 'INR';

    if (!cur) {
      const m = /\b(VND|USD|EUR|GBP|AED|SGD|THB|MYR|JPY|AUD|CAD)\b/i.exec(nar) ||
        /\b(VND|USD|EUR|GBP|AED|SGD|THB)\b/i.exec(hdr);
      cur = m ? m[1].toUpperCase() : 'INR';
    }

    let inrAmt = explicitInrAmt && explicitInrAmt > 0 ? explicitInrAmt : null;
    let origAmt = explicitOrigAmt && explicitOrigAmt > 0 ? explicitOrigAmt : null;

    if (!origAmt) {
      const fxNumMatch = nar.match(/\b(VND|USD|EUR|GBP|AED|SGD|THB|MYR|JPY|AUD|CAD)\s*([0-9][0-9,]*(?:\.\d+)?)/i) ||
        nar.match(/([0-9][0-9,]*(?:\.\d+)?)\s*(VND|USD|EUR|GBP|AED|SGD|THB|MYR|JPY|AUD|CAD)\b/i);
      if (fxNumMatch) {
        const token = fxNumMatch[1].match(/^[A-Za-z]+$/) ? fxNumMatch[2] : fxNumMatch[1];
        const parsedFx = cleanNumber(token);
        if (parsedFx && parsedFx > 0) origAmt = parsedFx;
      }
    }

    if (cur === 'INR') {
      const finalAmt = Math.round((inrAmt || rawAmount || 0) * 100) / 100;
      return {
        amount: finalAmt,
        original_currency: 'INR',
        original_amount: finalAmt,
        exchange_rate: 1.0,
      };
    }

    const defaultRate = DEFAULT_INR_RATES[cur] || 1.0;
    if (inrAmt && origAmt) {
      return {
        amount: Math.round(inrAmt * 100) / 100,
        original_currency: cur,
        original_amount: Math.round(origAmt * 100) / 100,
        exchange_rate: origAmt > 0 ? Math.round((inrAmt / origAmt) * 1e6) / 1e6 : defaultRate,
      };
    }
    if (inrAmt && !origAmt) {
      const estOrig = defaultRate > 0 ? Math.round((inrAmt / defaultRate) * 100) / 100 : inrAmt;
      return {
        amount: Math.round(inrAmt * 100) / 100,
        original_currency: cur,
        original_amount: estOrig,
        exchange_rate: defaultRate,
      };
    }

    const baseOrig = origAmt || rawAmount || 0;
    // Detect explicit @ rate in narration if present
    const rateMatch = /@\s*(\d+(?:\.\d+)?)/.exec(nar);
    const rate = rateMatch ? parseFloat(rateMatch[1]) : defaultRate;
    const convertedInr = Math.round(baseOrig * rate * 100) / 100;
    return {
      amount: convertedInr,
      original_currency: cur,
      original_amount: Math.round(baseOrig * 100) / 100,
      exchange_rate: rate,
    };
  }

  function extractTxnEnrichment(narration, explicitRef) {
    const nar = String(narration || '');
    const lower = nar.toLowerCase();

    const upiMatch = /([a-zA-Z0-9._-]+@[a-zA-Z0-9._-]+)/.exec(nar);
    const upiId = upiMatch ? upiMatch[1] : null;

    let refNo = explicitRef ? String(explicitRef).trim() : '';
    if (!refNo) {
      const m = /(?:UTR|REF(?:\s*NO)?|RRN|CHQ(?:\s*NO)?|TXN(?:\s*ID)?|UPI\/\d+\/)[:\s/#-]*([A-Za-z0-9]{8,22})/i.exec(nar) ||
        /\b(\d{12,18})\b/.exec(nar);
      if (m) refNo = m[1];
    }

    let detectedMode = 'Other';
    let suggestedMode = 'Other';
    if (lower.includes('upi') || upiId) {
      detectedMode = 'UPI';
      suggestedMode = 'UPI';
    } else if (lower.includes('neft')) {
      detectedMode = 'NEFT';
      suggestedMode = 'NEFT';
    } else if (lower.includes('imps')) {
      detectedMode = 'IMPS';
      suggestedMode = 'IMPS';
    } else if (lower.includes('rtgs')) {
      detectedMode = 'RTGS';
      suggestedMode = 'RTGS';
    } else if (lower.includes('pos') || lower.includes('card') || lower.includes('visa') || lower.includes('master')) {
      detectedMode = 'Card';
      suggestedMode = 'Card';
    } else if (lower.includes('atm') || lower.includes('cash')) {
      detectedMode = 'Cash';
      suggestedMode = 'Cash';
    }

    const isCcBill =
      /\b(credit\s*card|cc\s*bill|card\s*payment|cred\.club|cred\s*pay|sbi\s*card|hdfc\s*card|icici\s*card|axis\s*card|amex\s*pay|autopay\s*cc)\b/i.test(nar);

    let payee = null;
    const upiParts = nar.split(/[/|-]/).map((x) => x.trim()).filter(Boolean);
    if (upiId && upiParts.length >= 2) {
      payee = upiParts.find((p) => !/^(UPI|DR|CR|\d+)$/i.test(p) && !p.includes('@')) || upiId.split('@')[0];
    } else if (lower.includes('neft') || lower.includes('imps')) {
      payee = upiParts.slice(1, 3).join(' ').slice(0, 60) || null;
    } else if (nar.length > 0) {
      payee = nar.replace(/\b\d{10,}\b/g, '').trim().slice(0, 50) || null;
    }

    return {
      reference_no: refNo || null,
      upi_id: upiId,
      detected_mode: detectedMode,
      suggested_payment_mode: suggestedMode,
      is_cc_bill_payment: isCcBill,
      extracted_payee: payee,
    };
  }

  function detectStatementSourceSignalsClient(filename, metaText, rowsSample) {
    const sampleText = (rowsSample || [])
      .slice(0, 20)
      .map((r) => (Array.isArray(r) ? r.join(' ') : JSON.stringify(r)))
      .join(' ');
    const combined = `${filename || ''} ${metaText || ''} ${sampleText}`;
    const lower = combined.toLowerCase();

    let detectedKind = 'bank_account';
    let kindReason = 'Bank statement columns/metadata detected';
    if (lower.includes('cred') && (lower.includes('cred club') || lower.includes('cred pay') || filename.toLowerCase().includes('cred'))) {
      detectedKind = 'cred';
      kindReason = 'CRED statement indicators detected';
    } else if (lower.includes('paytm') || lower.includes('one97') || lower.includes('paytm wallet') || lower.includes('paytm payments')) {
      detectedKind = 'paytm';
      kindReason = 'Paytm statement indicators detected';
    } else if (
      /\b(credit\s*card|card\s*statement|card\s*no|card\s*number|minimum\s*amount\s*due|total\s*amount\s*due|credit\s*limit|reward\s*points)\b/i.test(lower) ||
      /(?:card|cc|visa|mastercard|rupay|amex|regalia|millennia|infinia|magnus|coral|amazon\s*pay)/i.test(filename)
    ) {
      detectedKind = 'credit_card';
      kindReason = 'Credit card statement indicators detected';
    }

    let detectedProvider = detectedKind === 'paytm' ? 'Paytm' : detectedKind === 'cred' ? 'CRED' : 'Bank';
    for (const [kw, label] of Object.entries(BANK_BRAND_MAP)) {
      if (lower.includes(kw)) {
        detectedProvider = label;
        break;
      }
    }

    const last4Set = new Set();
    const maskedPatterns = [
      /(?:x{2,}|\*{2,}|ending\s*(?:in|with)?|card\s*(?:no|number)?)[\s:.-]*[x*]*(\d{4})\b/gi,
      /(?:a\/c|acct|account)\s*(?:no|number)?[\s:.-]*[x*]*(\d{4})\b/gi,
      /[_-](\d{4})(?=[_.-]|$)/gi,
    ];
    for (const re of maskedPatterns) {
      let m;
      while ((m = re.exec(combined)) !== null) {
        if (!/^202[0-9]$/.test(m[1])) last4Set.add(m[1]);
      }
    }
    const last4Candidates = Array.from(last4Set);
    const primaryLast4 = last4Candidates[0] || null;

    let suggestedName = detectedProvider;
    if (detectedKind === 'credit_card') {
      suggestedName = primaryLast4 ? `${detectedProvider} Credit Card ••••${primaryLast4}` : `${detectedProvider} Credit Card`;
    } else if (detectedKind === 'paytm') {
      suggestedName = primaryLast4 ? `Paytm App ••••${primaryLast4}` : 'Paytm Wallet & UPI';
    } else if (detectedKind === 'cred') {
      suggestedName = 'CRED App';
    } else {
      suggestedName = primaryLast4 ? `${detectedProvider} Bank ••••${primaryLast4}` : `${detectedProvider} Bank Account`;
    }

    return {
      detected_kind: detectedKind,
      detected_provider: detectedProvider,
      last4_candidates: last4Candidates,
      primary_last4: primaryLast4,
      suggested_name: suggestedName,
      kind_reason: kindReason,
      combined_meta: combined.slice(0, 2000),
    };
  }

  function findTableHeaderIndex(aoa) {
    for (let i = 0; i < Math.min(aoa.length, 45); i++) {
      const row = (aoa[i] || []).map((c) => String(c || '').trim().toLowerCase());
      const nonEmpty = row.filter(Boolean);
      if (nonEmpty.length < 2) continue;
      const joined = nonEmpty.join(' ');
      const hasDate = /\b(date|txn\s*date|transaction\s*date|value\s*date|posting\s*date)\b/.test(joined);
      const hasAmt = /\b(amount|debit|credit|withdrawal|deposit|dr|cr|inr|paid|received|spend)\b/.test(joined);
      if (hasDate && hasAmt) return i;
    }
    return -1;
  }

  function mapTableColumns(headers) {
    const norm = headers.map((h) => String(h || '').trim().toLowerCase());
    const idx = {
      date: -1, value_date: -1, narration: -1, debit: -1, credit: -1,
      amount: -1, direction: -1, balance: -1, ref: -1,
      currency: -1, orig_amount: -1, inr_amount: -1, payee: -1,
    };
    norm.forEach((h, i) => {
      if (!h) return;
      if (idx.value_date === -1 && /value\s*date/.test(h)) idx.value_date = i;
      else if (idx.date === -1 && /(date|txn\s*date|trans.*date|posting)/.test(h)) idx.date = i;
      else if (idx.currency === -1 && /\b(currency|curr|ccy|fx)\b/.test(h)) idx.currency = i;
      else if (idx.orig_amount === -1 && /(orig|foreign|billed\s*fx|txn\s*amt\s*\(fx\)|fx\s*amount)/.test(h)) idx.orig_amount = i;
      else if (idx.inr_amount === -1 && /(inr\s*amount|amount\s*\(?inr\)?|local\s*amount|converted\s*inr)/.test(h)) idx.inr_amount = i;
      else if (idx.debit === -1 && /(debit|withdrawal|dr\b|paid\s*out|spent)/.test(h) && !/credit/.test(h)) idx.debit = i;
      else if (idx.credit === -1 && /(credit|deposit|cr\b|received)/.test(h) && !/debit/.test(h)) idx.credit = i;
      else if (idx.direction === -1 && /(dr\/cr|cr\/dr|type|txn\s*type|indicator)/.test(h)) idx.direction = i;
      else if (idx.amount === -1 && /(amount|amt|value)/.test(h)) idx.amount = i;
      else if (idx.balance === -1 && /(balance|closing|avail)/.test(h)) idx.balance = i;
      else if (idx.ref === -1 && /(ref|utr|rrn|chq|cheque|txn\s*id|transaction\s*id)/.test(h)) idx.ref = i;
      else if (idx.payee === -1 && /(payee|merchant|beneficiary|to\/from|paid\s*to)/.test(h)) idx.payee = i;
      else if (idx.narration === -1 && /(narration|description|particulars|remarks|details|merchant|activity|summary)/.test(h)) idx.narration = i;
    });
    if (idx.narration === -1 && idx.payee !== -1) idx.narration = idx.payee;
    return idx;
  }

  function parseRowsFromAOA(aoa, detectedHintCurrency) {
    const headerIdx = findTableHeaderIndex(aoa);
    const metaLines = [];
    for (let i = 0; i < (headerIdx === -1 ? Math.min(aoa.length, 30) : headerIdx); i++) {
      const txt = (aoa[i] || []).map((c) => String(c || '').trim()).filter(Boolean).join(' ');
      if (txt) metaLines.push(txt);
    }
    if (headerIdx === -1) return { txns: [], metaText: metaLines.join('\n') };

    const headers = aoa[headerIdx] || [];
    const headerText = headers.join(' ');
    const cols = mapTableColumns(headers);
    if (cols.date === -1) return { txns: [], metaText: metaLines.join('\n') };

    const txns = [];
    for (let r = headerIdx + 1; r < aoa.length; r++) {
      const row = aoa[r] || [];
      const dt = parseDateISO(row[cols.date]);
      if (!dt) continue;

      const narParts = [];
      if (cols.payee !== -1 && cols.payee !== cols.narration && row[cols.payee]) narParts.push(String(row[cols.payee]).trim());
      if (cols.narration !== -1 && row[cols.narration]) narParts.push(String(row[cols.narration]).trim());
      if (!narParts.length) {
        row.forEach((cell, idx) => {
          if (idx !== cols.date && idx !== cols.debit && idx !== cols.credit && idx !== cols.amount && idx !== cols.balance && cell) {
            const s = String(cell).trim();
            if (s && !/^\d+(\.\d+)?$/.test(s)) narParts.push(s);
          }
        });
      }
      const rawNarration = narParts.join(' | ').trim() || 'Bank Transaction';

      let direction = 'DEBIT';
      let rawAmt = null;
      let parsedCur = cols.currency !== -1 ? String(row[cols.currency] || '').trim().toUpperCase() : (detectedHintCurrency || '');

      if (cols.debit !== -1 || cols.credit !== -1) {
        const dRes = cols.debit !== -1 ? extractCurrencyAndAmount(row[cols.debit], parsedCur) : { amt: null, cur: null };
        const cRes = cols.credit !== -1 ? extractCurrencyAndAmount(row[cols.credit], parsedCur) : { amt: null, cur: null };
        if (dRes.amt && Math.abs(dRes.amt) > 0) {
          direction = 'DEBIT';
          rawAmt = Math.abs(dRes.amt);
          parsedCur = parsedCur || dRes.cur;
        } else if (cRes.amt && Math.abs(cRes.amt) > 0) {
          direction = 'CREDIT';
          rawAmt = Math.abs(cRes.amt);
          parsedCur = parsedCur || cRes.cur;
        }
      }

      if ((rawAmt === null || rawAmt <= 0) && cols.amount !== -1) {
        const rawCell = String(row[cols.amount] || '').trim();
        const aRes = extractCurrencyAndAmount(rawCell, parsedCur);
        if (aRes.amt !== null && aRes.amt !== 0) {
          rawAmt = Math.abs(aRes.amt);
          parsedCur = parsedCur || aRes.cur;
          const dirCell = cols.direction !== -1 ? String(row[cols.direction] || '').trim().toUpperCase() : '';
          if (dirCell.includes('CR') || dirCell === 'CREDIT' || /\bCR\b/i.test(rawCell) || rawCell.startsWith('+')) {
            direction = 'CREDIT';
          } else if (aRes.amt > 0 && !rawCell.startsWith('-') && !/\bDR\b/i.test(rawCell) && dirCell === '' && /credit|refund|cashback|salary|deposit|received/i.test(rawNarration)) {
            direction = 'CREDIT';
          } else if (aRes.amt < 0 || /\bDR\b/i.test(rawCell) || dirCell.includes('DR') || dirCell === 'DEBIT') {
            direction = 'DEBIT';
          }
        }
      }

      if (!rawAmt || rawAmt <= 0) continue;

      const explicitOrig = cols.orig_amount !== -1 ? cleanNumber(row[cols.orig_amount]) : null;
      const explicitInr = cols.inr_amount !== -1 ? cleanNumber(row[cols.inr_amount]) : null;
      const fx = resolveFxFields(rawAmt, parsedCur, explicitOrig, explicitInr, rawNarration, headerText);

      const closingBal = cols.balance !== -1 ? cleanNumber(row[cols.balance]) : null;
      const refVal = cols.ref !== -1 ? String(row[cols.ref] || '').trim() : '';
      const enrich = extractTxnEnrichment(rawNarration, refVal);
      if (cols.payee !== -1 && row[cols.payee]) {
        enrich.extracted_payee = String(row[cols.payee]).trim() || enrich.extracted_payee;
      }

      txns.push({
        txn_date: dt,
        value_date: cols.value_date !== -1 ? parseDateISO(row[cols.value_date]) : null,
        raw_narration: rawNarration,
        direction,
        amount: fx.amount,
        original_currency: fx.original_currency,
        original_amount: fx.original_amount,
        exchange_rate: fx.exchange_rate,
        closing_balance: closingBal,
        reference_no: enrich.reference_no,
        upi_id: enrich.upi_id,
        extracted_payee: enrich.extracted_payee,
        detected_mode: enrich.detected_mode,
        suggested_payment_mode: enrich.suggested_payment_mode,
        is_cc_bill_payment: enrich.is_cc_bill_payment,
        extra_metadata_json: JSON.stringify({
          source_row: r + 1,
          original_currency: fx.original_currency,
          original_amount: fx.original_amount,
        }),
      });
    }

    return { txns, metaText: `${metaLines.join('\n')}\n${headerText}` };
  }

  async function extractPdfLines(arrayBuffer) {
    if (!global.pdfjsLib) {
      throw new Error('PDF parser library (PDF.js) did not load. Check internet connection.');
    }
    global.pdfjsLib.GlobalWorkerOptions.workerSrc =
      'https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/pdf.worker.min.js';

    const pdf = await global.pdfjsLib.getDocument({ data: arrayBuffer }).promise;
    const allLines = [];

    for (let p = 1; p <= pdf.numPages; p++) {
      const page = await pdf.getPage(p);
      const tc = await page.getTextContent();
      const rowsByY = [];

      for (const item of tc.items) {
        const str = (item.str || '').trim();
        if (!str) continue;
        const x = item.transform[4];
        const y = item.transform[5];
        let bucket = rowsByY.find((b) => Math.abs(b.y - y) <= 3.2);
        if (!bucket) {
          bucket = { y, items: [] };
          rowsByY.push(bucket);
        }
        bucket.items.push({ x, str });
      }

      rowsByY.sort((a, b) => b.y - a.y);
      for (const b of rowsByY) {
        b.items.sort((a, c) => a.x - c.x);
        const lineText = b.items.map((it) => it.str).join(' ');
        if (lineText.trim()) allLines.push(lineText.trim());
      }
    }
    return allLines;
  }

  function parsePdfTextLines(lines) {
    const txns = [];
    const metaLines = lines.slice(0, 35);
    const fullMeta = metaLines.join('\n');
    const dateStartRe = /^(\d{1,2}[-/.]\d{1,2}[-/.]\d{2,4}|\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}[\s-]+[A-Za-z]{3,9}[\s,-]+\d{2,4})\b/;

    const grouped = [];
    let current = null;
    for (const line of lines) {
      if (/^(page\s+\d+|opening balance|closing balance|statement summary|total\s+amount\s+due)/i.test(line)) {
        continue;
      }
      if (dateStartRe.test(line)) {
        if (current) grouped.push(current);
        current = line;
      } else if (current) {
        current += ' ' + line;
      }
    }
    if (current) grouped.push(current);

    for (const block of grouped) {
      const m = dateStartRe.exec(block);
      if (!m) continue;
      const dt = parseDateISO(m[1]);
      if (!dt) continue;

      const rest = block.slice(m[0].length).trim();
      // Extract money tokens (with optional Cr/Dr or currency token)
      const amtMatches = [...rest.matchAll(/(?:(VND|USD|EUR|GBP|AED|SGD|THB|INR|RS\.?|₹)\s*)?(\d{1,3}(?:,\d{3})*(?:\.\d{1,2})?|\d+\.\d{2})(?:\s*(CR|DR))?/gi)];
      const candidates = [];
      for (const am of amtMatches) {
        const num = cleanNumber(am[2]);
        if (num && num > 0 && !(num >= 1900 && num <= 2099 && !am[2].includes('.') && !am[2].includes(','))) {
          candidates.push({
            num,
            cur: am[1] ? am[1].toUpperCase().replace(/^RS\.?|₹$/, 'INR') : null,
            tag: (am[3] || '').toUpperCase(),
            raw: am[0],
          });
        }
      }
      if (!candidates.length) continue;

      // Typically the primary transaction amount is the first or second-to-last monetary token (last might be balance)
      let picked = candidates[0];
      if (candidates.length >= 2 && candidates[candidates.length - 1].num > candidates[0].num * 2 && !candidates[candidates.length - 1].tag) {
        picked = candidates[candidates.length - 2];
      } else if (candidates.length === 1) {
        picked = candidates[0];
      } else {
        picked = candidates.find((c) => c.tag) || candidates[0];
      }

      let direction = 'DEBIT';
      if (picked.tag === 'CR' || /\bCR\b/i.test(rest) || /\b(credit|refund|cashback|received|deposit|payment received)\b/i.test(rest)) {
        direction = 'CREDIT';
      }

      const fxToken = candidates.find((c) => c.cur && c.cur !== 'INR');
      const inrToken = candidates.find((c) => (!c.cur || c.cur === 'INR') && c !== fxToken);
      const fx = resolveFxFields(
        picked.num,
        fxToken ? fxToken.cur : (picked.cur || ''),
        fxToken ? fxToken.num : null,
        fxToken && inrToken ? inrToken.num : null,
        rest,
        fullMeta
      );

      const enrich = extractTxnEnrichment(rest, '');
      txns.push({
        txn_date: dt,
        value_date: null,
        raw_narration: rest.slice(0, 240),
        direction,
        amount: fx.amount,
        original_currency: fx.original_currency,
        original_amount: fx.original_amount,
        exchange_rate: fx.exchange_rate,
        closing_balance: null,
        reference_no: enrich.reference_no,
        upi_id: enrich.upi_id,
        extracted_payee: enrich.extracted_payee,
        detected_mode: enrich.detected_mode,
        suggested_payment_mode: enrich.suggested_payment_mode,
        is_cc_bill_payment: enrich.is_cc_bill_payment,
        extra_metadata_json: JSON.stringify({
          pdf_line: block.slice(0, 200),
          original_currency: fx.original_currency,
          original_amount: fx.original_amount,
        }),
      });
    }

    return { txns, metaText: fullMeta };
  }

  async function parseStatementFileClient(file) {
    const filename = file.name || 'statement.csv';
    const ext = filename.split('.').pop().toLowerCase();
    const buf = await file.arrayBuffer();
    const fileHash = await sha256Hex(buf);
    const b64 = arrayBufferToBase64(buf);

    let allTxns = [];
    let combinedMeta = '';
    let sampleRows = [];
    let fileType = ext || 'csv';

    if (ext === 'pdf') {
      fileType = 'pdf';
      const lines = await extractPdfLines(buf);
      const parsed = parsePdfTextLines(lines);
      allTxns = parsed.txns;
      combinedMeta = parsed.metaText;
      sampleRows = lines.slice(0, 15).map((l) => [l]);
    } else if (ext === 'xlsx' || ext === 'xls' || ext === 'csv' || ext === 'tsv') {
      if (!global.XLSX) {
        throw new Error('Excel/CSV parser library (SheetJS) did not load. Check internet connection.');
      }
      fileType = ext === 'xls' ? 'xls' : ext === 'xlsx' ? 'xlsx' : 'csv';
      let wb;
      if (ext === 'csv' || ext === 'tsv') {
        const text = new TextDecoder('utf-8').decode(buf);
        wb = global.XLSX.read(text, { type: 'string', raw: true });
      } else {
        wb = global.XLSX.read(buf, { type: 'array', cellDates: false });
      }

      const metaParts = [];
      for (const sName of wb.SheetNames) {
        const ws = wb.Sheets[sName];
        const aoa = global.XLSX.utils.sheet_to_json(ws, { header: 1, raw: true, defval: '' });
        if (!sampleRows.length && aoa.length) sampleRows = aoa.slice(0, 15);
        const parsed = parseRowsFromAOA(aoa, '');
        if (parsed.metaText) metaParts.push(parsed.metaText);
        if (parsed.txns.length) allTxns.push(...parsed.txns);
      }
      combinedMeta = metaParts.join('\n');
    } else {
      throw new Error(`Unsupported file format '.${ext}'. Upload CSV, XLSX, XLS, or PDF.`);
    }

    const signals = detectStatementSourceSignalsClient(filename, combinedMeta, sampleRows);
    for (const t of allTxns) {
      const emi = detectEmiDetailsClient(t.raw_narration, signals.detected_kind);
      t.emi_component = emi.emi_component;
      t.emi_plan = emi.emi_plan;
      t.auto_expense_type = emi.auto_expense_type;
      t.auto_description = emi.auto_description;
    }
    return {
      filename,
      file_type: fileType,
      file_hash: fileHash,
      base64_content: b64,
      signals,
      transactions: allTxns,
    };
  }

  function detectEmiDetailsClient(narration, accountKind) {
    const text = String(narration || '').replace(/\s+/g, ' ').trim();
    const upper = text.toUpperCase();
    if (!text) return { emi_component: null, emi_plan: null, auto_expense_type: null, auto_description: null };

    const instMatch = /\b(?:INST(?:ALL?MENT)?|EMI)?\s*[-:#]?\s*(\d{1,2})\s*(?:\/|OF)\s*(\d{1,2})\b/i.exec(upper);
    const planLabel = instMatch ? `EMI ${instMatch[1]}/${instMatch[2]}` : null;
    const isEmiCtx = /\b(SMARTEMI|INSTANT\s*EMI|FLEXIPAY|MERCHANT\s*EMI|OFFUS\s*EMI|IPAY\s*EMI|EASYEMI|LOAN\s*ON\s*CARD|EMI)\b/i.test(upper);

    if (/\b(IGST|CGST|SGST|UTGST|SERVICE\s*TAX)\b|\bGST\s*(?:@|ON\b|CHARGES?|AMOUNT|FEE)|\bON\s+(?:EMI|INT(?:EREST)?|MARKUP|FEE)\b.*\bGST\b|\bTAX\s+ON\s+(?:EMI|INTEREST)\b/i.test(upper)) {
      if (accountKind === 'credit_card' || isEmiCtx || /\b(IGST|CGST|SGST|INTEREST|MARKUP|FEE)\b/i.test(upper)) {
        return {
          emi_component: 'tax',
          emi_plan: planLabel || 'GST / IGST',
          auto_expense_type: 'Taxes / GST / Compliance',
          auto_description: `Tax / GST on Card EMI — ${text.slice(0, 70)}`,
        };
      }
    }

    if (!upper.includes("INT'L") && !upper.includes('INTL ') &&
      (/\b(?:INT(?:EREST)?\s*(?:AMT|AMOUNT|COMPONENT|CHARGES?|ON\s*EMI)|FINANCE\s*CHARGES?)\b|(?:SMARTEMI|INSTANT\s*EMI|FLEXIPAY|MERCHANT\s*EMI|LOAN\s*ON\s*CARD|EMI)\b.*\bINT(?:EREST)?\b/i.test(upper))) {
      return {
        emi_component: 'interest',
        emi_plan: planLabel || 'EMI Interest',
        auto_expense_type: 'EMI Interest / Extra',
        auto_description: `EMI Extra / Interest (${planLabel || 'Card'}) — ${text.slice(0, 65)}`,
      };
    }

    if ((/\b(?:PRIN(?:CIPAL)?\s*(?:AMT|AMOUNT|COMPONENT)?)\b|(?:SMARTEMI|INSTANT\s*EMI|FLEXIPAY|MERCHANT\s*EMI|OFFUS\s*EMI|IPAY\s*EMI|EASYEMI|LOAN\s*ON\s*CARD)\b|\bEMI\b.*\b(?:INSTALLMENT|INSTALMENT|DEBIT|PRINCIPAL|REPAYMENT)\b/i.test(upper)
      || (isEmiCtx && planLabel !== null)) && (accountKind === 'credit_card' || isEmiCtx)) {
      return {
        emi_component: 'principal',
        emi_plan: planLabel || 'EMI Principal',
        auto_expense_type: 'EMI Principal Repayment',
        auto_description: `EMI Principal (${planLabel || 'Card EMI'}) — ${text.slice(0, 65)}`,
      };
    }

    if (/\b(LATE\s*PAYMENT\s*FEE|OVERLIMIT\s*FEE|CONVERSION\s*FEE|PROCESSING\s*FEE|FORECLOSURE\s*FEE|PRECLOSURE\s*FEE|ANNUAL\s*FEE|RENEWAL\s*FEE|JOINING\s*FEE|MARKUP\s*FEE|FOREX\s*MARKUP|CURRENCY\s*CONVERSION\s*FEE|CASH\s*ADVANCE\s*FEE|FUEL\s*SURCHARGE|RAILWAY\s*SURCHARGE|PENALTY\s*CHARGES?|CARD\s*CHARGES?)\b/i.test(upper)) {
      return {
        emi_component: 'charges',
        emi_plan: 'Card Fee / Charge',
        auto_expense_type: 'Bank Charges & Interest',
        auto_description: `Card Fee / Charge — ${text.slice(0, 70)}`,
      };
    }

    return { emi_component: null, emi_plan: null, auto_expense_type: null, auto_description: null };
  }

  const LEDGER_HEADERS = [
    'Txn ID',
    'Date',
    'Account / Card',
    'Bank / App',
    'Transaction Bucket',
    'Company',
    'Project',
    'Expense Type',
    'Description / Purpose',
    'Payee / Merchant',
    'Dr/Cr',
    'Debit Amount (INR)',
    'Credit Amount (INR)',
    'Closing Balance',
    'Paid By (UPI/Card/NEFT/Cash)',
    'Bill Available',
    'Bill Number',
    'Bill Drive Link',
    'Reference / UTR',
    'UPI ID',
    'Raw Narration',
    'Tag Status',
    'Tagged By',
    'Tagged At',
    'Statement File',
    'Original Currency',
    'Original Amount',
  ];

  function toLedgerRow(r) {
    const isDebit = r.direction === 'DEBIT';
    const amt = Math.round(Number(r.amount || 0) * 100) / 100;
    return [
      r.id,
      r.txn_date || '',
      r.account_name || '',
      r.bank_name || '',
      bucketLabel(r.classification),
      r.company_name || '',
      r.project_name || '',
      r.expense_type || '',
      r.description || '',
      r.extracted_payee || '',
      r.direction || 'DEBIT',
      isDebit ? amt : 0,
      !isDebit ? amt : 0,
      r.closing_balance !== null && r.closing_balance !== undefined ? r.closing_balance : '',
      r.payment_mode || '',
      r.bill_available ? 'Yes' : 'No',
      r.bill_number || '',
      r.bill_drive_url || '',
      r.reference_no || '',
      r.upi_id || '',
      r.raw_narration || '',
      r.tag_status ? r.tag_status[0].toUpperCase() + r.tag_status.slice(1) : 'Untagged',
      r.tagged_by_name || '',
      r.tagged_at || '',
      r.statement_filename || '',
      r.original_currency || 'INR',
      r.original_amount !== null && r.original_amount !== undefined ? r.original_amount : amt,
    ];
  }

  function safeSheetTitle(rawTitle, usedTitles) {
    let base = String(rawTitle || 'Sheet').replace(/[\\/*?:\[\]]/g, '-').trim().slice(0, 31) || 'Sheet';
    let title = base;
    let n = 2;
    while (usedTitles.has(title)) {
      const suffix = ` (${n++})`;
      title = base.slice(0, 31 - suffix.length) + suffix;
    }
    usedTitles.add(title);
    return title;
  }

  function exportCaExcelClient(ledgerRows, summary, accounts, orgName) {
    if (!global.XLSX) throw new Error('SheetJS library did not load.');
    const XLSX = global.XLSX;
    const wb = XLSX.utils.book_new();
    const used = new Set();
    const ov = (summary && summary.overview) || {};

    // 1. CA Summary
    const sumAoa = [
      [`${orgName || 'AccountsFlow'} — Chartered Accountant (CA) Summary Report`],
      [`Generated: ${new Date().toISOString().slice(0, 19).replace('T', ' ')} UTC | Edit 'Master Ledger (Editable)' and re-upload to sync.`],
      [],
      ['Accounting Bucket', 'Txn Count', 'Outflow (Debit INR)', 'Inflow (Credit INR)', 'CA Note'],
      ['Paid for Company Expense', ov.company_expense_count || 0, Math.round((ov.company_expense_debits || 0) * 100) / 100, Math.round((ov.company_expense_credits || 0) * 100) / 100, 'Direct company expenses'],
      ['Gave Brother for Company Expense', ov.brother_advance_count || 0, Math.round((ov.brother_advance_debits || 0) * 100) / 100, Math.round((ov.brother_advance_credits || 0) * 100) / 100, 'Brother imprest / advance'],
      ['Personal Expense', ov.personal_count || 0, Math.round((ov.personal_debits || 0) * 100) / 100, Math.round((ov.personal_credits || 0) * 100) / 100, 'Excluded from company P&L'],
      ['CC Bill / Self Transfer / Income', ov.transfer_count || 0, Math.round((ov.transfer_debits || 0) * 100) / 100, Math.round((ov.transfer_credits || 0) * 100) / 100, 'Contra / Internal transfers'],
      ['Missing Business Bills', ov.business_bills_missing_count || 0, Math.round((ov.business_bills_missing_amount || 0) * 100) / 100, 0, 'Business debits without bill'],
    ];
    XLSX.utils.book_append_sheet(wb, XLSX.utils.aoa_to_sheet(sumAoa), safeSheetTitle('CA Summary', used));

    // 2. Master Ledger
    const masterAoa = [LEDGER_HEADERS, ...ledgerRows.map(toLedgerRow)];
    XLSX.utils.book_append_sheet(wb, XLSX.utils.aoa_to_sheet(masterAoa), safeSheetTitle('Master Ledger (Editable)', used));

    // 3. Bucket sheets
    const coRows = ledgerRows.filter((r) => r.classification === 'company_expense' || r.classification === 'business');
    XLSX.utils.book_append_sheet(wb, XLSX.utils.aoa_to_sheet([LEDGER_HEADERS, ...coRows.map(toLedgerRow)]), safeSheetTitle('Company Expenses', used));

    const broRows = ledgerRows.filter((r) => r.classification === 'brother_advance');
    XLSX.utils.book_append_sheet(wb, XLSX.utils.aoa_to_sheet([LEDGER_HEADERS, ...broRows.map(toLedgerRow)]), safeSheetTitle('Brother Advances', used));

    const perRows = ledgerRows.filter((r) => r.classification === 'personal');
    XLSX.utils.book_append_sheet(wb, XLSX.utils.aoa_to_sheet([LEDGER_HEADERS, ...perRows.map(toLedgerRow)]), safeSheetTitle('Personal Transactions', used));

    // 4. By Company & Project
    const cpRows = (summary && summary.by_project) || [];
    const cpAoa = [
      ['Company', 'Project', 'Txns', 'Total Debit (INR)', 'Total Credit (INR)', 'Bills Yes', 'Bills No'],
      ...cpRows.map((p) => [p.company_name, p.project_name, p.txn_count, Math.round((p.total_debit || 0) * 100) / 100, Math.round((p.total_credit || 0) * 100) / 100, p.bills_yes || 0, p.bills_no || 0]),
    ];
    XLSX.utils.book_append_sheet(wb, XLSX.utils.aoa_to_sheet(cpAoa), safeSheetTitle('By Company & Project', used));

    // 5. Dedicated Per-Card / Per-Account tabs
    for (const acc of (accounts || [])) {
      const accRows = ledgerRows.filter((r) => Number(r.bank_account_id) === Number(acc.id));
      const prefix = acc.account_kind === 'credit_card' ? 'Card - ' : acc.account_kind === 'paytm' ? 'Paytm - ' : acc.account_kind === 'cred' ? 'CRED - ' : 'Bank - ';
      XLSX.utils.book_append_sheet(wb, XLSX.utils.aoa_to_sheet([LEDGER_HEADERS, ...accRows.map(toLedgerRow)]), safeSheetTitle(prefix + acc.account_name, used));
    }

    // 6. Missing Bills
    const missRows = ledgerRows.filter(
      (r) => (r.classification === 'company_expense' || r.classification === 'brother_advance' || r.classification === 'business') &&
        r.direction === 'DEBIT' && !r.bill_available
    );
    XLSX.utils.book_append_sheet(wb, XLSX.utils.aoa_to_sheet([LEDGER_HEADERS, ...missRows.map(toLedgerRow)]), safeSheetTitle('Missing Bills', used));

    XLSX.writeFile(wb, 'AccountsFlow_CA_Report.xlsx');
  }

  function exportCaPdfClient(ledgerRows, summary, orgName) {
    if (!global.jspdf || !global.jspdf.jsPDF) {
      throw new Error('PDF generator library (jsPDF) did not load.');
    }
    const { jsPDF } = global.jspdf;
    const doc = new jsPDF({ orientation: 'landscape', unit: 'pt', format: 'a4' });
    const ov = (summary && summary.overview) || {};
    const fmt = (n) => 'INR ' + Number(n || 0).toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });

    doc.setFontSize(16);
    doc.setTextColor(15, 23, 42);
    doc.text(`${orgName || 'AccountsFlow'} — Chartered Accountant (CA) Audit Report`, 36, 40);
    doc.setFontSize(9.5);
    doc.setTextColor(100, 116, 139);
    doc.text(`Generated: ${new Date().toISOString().slice(0, 19).replace('T', ' ')} UTC | Transactions: ${ledgerRows.length}`, 36, 56);

    doc.autoTable({
      startY: 72,
      head: [['Accounting Bucket', 'Count', 'Total Outflow (Debit)', 'Total Inflow (Credit)', 'CA Handling']],
      body: [
        ['Paid for Company Expense', ov.company_expense_count || 0, fmt(ov.company_expense_debits), fmt(ov.company_expense_credits), 'Company Expense'],
        ['Gave Brother for Company Expense', ov.brother_advance_count || 0, fmt(ov.brother_advance_debits), fmt(ov.brother_advance_credits), 'Brother Imprest'],
        ['Personal Expense', ov.personal_count || 0, fmt(ov.personal_debits), fmt(ov.personal_credits), 'Personal Drawings'],
        ['CC Bill / Self Transfer / Income', ov.transfer_count || 0, fmt(ov.transfer_debits), fmt(ov.transfer_credits), 'Contra / Excluded'],
        ['Missing Business Bills', ov.business_bills_missing_count || 0, fmt(ov.business_bills_missing_amount), '-', 'Action Required'],
      ],
      styles: { fontSize: 8.5, cellPadding: 5 },
      headStyles: { fillColor: [37, 99, 235] },
      margin: { left: 36, right: 36 },
    });

    const bodyRows = ledgerRows.map((r) => [
      r.txn_date || '',
      `${r.account_name || ''} (${r.bank_name || ''})`.slice(0, 26),
      bucketLabel(r.classification).slice(0, 22),
      `${r.company_name || '-'}${r.project_name ? ' / ' + r.project_name : ''}`.slice(0, 26),
      (r.description || r.extracted_payee || r.raw_narration || '').slice(0, 36),
      r.payment_mode || '-',
      r.direction === 'DEBIT' ? Number(r.amount || 0).toFixed(2) : '-',
      r.direction === 'CREDIT' ? Number(r.amount || 0).toFixed(2) : '-',
      r.original_currency && r.original_currency !== 'INR' ? `${r.original_currency} ${Number(r.original_amount || 0).toFixed(0)}` : 'INR',
      r.bill_available ? (r.bill_number || 'Yes') : 'No',
    ]);

    doc.autoTable({
      startY: (doc.lastAutoTable ? doc.lastAutoTable.finalY : 200) + 18,
      head: [['Date', 'Source', 'Bucket', 'Company / Project', 'Description / Payee', 'Mode', 'Debit (INR)', 'Credit (INR)', 'Orig Cur', 'Bill']],
      body: bodyRows,
      styles: { fontSize: 7.5, cellPadding: 4, overflow: 'linebreak' },
      headStyles: { fillColor: [15, 23, 42] },
      margin: { left: 36, right: 36 },
    });

    doc.save('AccountsFlow_CA_Report.pdf');
  }

  async function parseEditedExcelClient(file) {
    if (!global.XLSX) throw new Error('SheetJS library did not load.');
    const buf = await file.arrayBuffer();
    const wb = global.XLSX.read(buf, { type: 'array', cellDates: false });
    const priority = ['Master Ledger (Editable)', 'Company Expenses', 'Brother Advances', 'Personal Transactions'];
    const targetName = priority.find((n) => wb.SheetNames.includes(n)) || wb.SheetNames[0];
    const ws = wb.Sheets[targetName];
    const aoa = global.XLSX.utils.sheet_to_json(ws, { header: 1, raw: false, defval: '' });
    if (aoa.length < 2) throw new Error('Spreadsheet does not contain transaction rows.');

    const headers = aoa[0].map((c) => String(c || '').trim().toLowerCase());
    const col = {};
    headers.forEach((h, i) => {
      if (h === 'txn id' || h === 'id') col.id = i;
      else if (['transaction bucket', 'classification', 'bucket', 'category'].includes(h)) col.classification = i;
      else if (h === 'company') col.company_name = i;
      else if (h === 'project') col.project_name = i;
      else if (['expense type', 'type'].includes(h)) col.expense_type = i;
      else if (['description / purpose', 'description', 'purpose'].includes(h)) col.description = i;
      else if (['paid by (upi/card/neft/cash)', 'paid by', 'payment mode', 'mode'].includes(h)) col.payment_mode = i;
      else if (['bill available', 'bill'].includes(h)) col.bill_available = i;
      else if (['bill number', 'bill no', 'invoice no'].includes(h)) col.bill_number = i;
      else if (['tag status', 'status'].includes(h)) col.tag_status = i;
    });
    if (col.id === undefined) throw new Error('Missing "Txn ID" column in Excel sheet.');

    const rows = [];
    for (let r = 1; r < aoa.length; r++) {
      const line = aoa[r];
      const rawId = line[col.id];
      const tid = parseInt(rawId, 10);
      if (!tid) continue;
      const getVal = (k) => (col[k] !== undefined && line[col[k]] !== undefined ? String(line[col[k]]).trim() : '');
      const billRaw = getVal('bill_available').toLowerCase();
      const billBool = ['yes', 'true', '1', 'y', 'available'].includes(billRaw) ? 1 : ['no', 'false', '0', 'n', 'missing'].includes(billRaw) ? 0 : undefined;
      const clsNorm = normalizeBucketClient(getVal('classification'));
      rows.push({
        id: tid,
        classification: clsNorm || undefined,
        company_name: getVal('company_name'),
        project_name: getVal('project_name'),
        expense_type: getVal('expense_type'),
        description: getVal('description'),
        payment_mode: getVal('payment_mode'),
        bill_available: billBool !== undefined ? billBool : 0,
        bill_number: getVal('bill_number'),
        tag_status: getVal('tag_status').toLowerCase() || (getVal('description') || getVal('company_name') || clsNorm === 'personal' ? 'tagged' : 'untagged'),
      });
    }
    return rows;
  }

  global.AccountsFlowClient = {
    parseStatementFileClient,
    exportCaExcelClient,
    exportCaPdfClient,
    parseEditedExcelClient,
    detectStatementSourceSignalsClient,
    DEFAULT_INR_RATES,
  };
})(window);

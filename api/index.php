<?php
/**
 * AccountsFlow - Self-Contained PHP + SQLite Backend for Hostinger Shared Hosting
 * Compatible with PHP 7.4+ / 8.x with PDO_SQLite + cURL.
 */

declare(strict_types=1);

error_reporting(E_ALL);
ini_set('display_errors', '0');

define('DEFAULT_DRIVE_FOLDER_ID', '1jMuTAE25-zPk0D2SN02jG3svLHfdS9mI');
define('DEFAULT_SPREADSHEET_ID', '1ADh2nzdS4z8w6gUpxfKloh7P-7qulSO_cFjBiJVmlyY');
define('DEFAULT_APPS_SCRIPT_URL', 'https://script.google.com/macros/s/AKfycbyVu6IzgcvKsympM9oCLgN-JL-SgaD-4jFjY9S2dGjgpOpYNkRx9KWFYKmIBaVH3htY/exec');

$BASE_DIR = dirname(__DIR__);
$STORAGE_ROOT = $BASE_DIR;
$STORAGE_MODE = 'public_html_local';

$candidates = [];
$env_dir = getenv('ACCOUNTSFLOW_STORAGE_DIR');
if ($env_dir) {
    $candidates[] = ['dir' => rtrim($env_dir, '/'), 'mode' => 'env_custom'];
}
$parent_dir = dirname($BASE_DIR);
if ($parent_dir && $parent_dir !== '/' && $parent_dir !== $BASE_DIR) {
    $candidates[] = ['dir' => $parent_dir . '/accountsflow_persistent', 'mode' => 'persistent_parent'];
}
$grand_dir = $parent_dir ? dirname($parent_dir) : '';
if ($grand_dir && $grand_dir !== '/' && $grand_dir !== $parent_dir) {
    $candidates[] = ['dir' => $grand_dir . '/accountsflow_persistent', 'mode' => 'persistent_grandparent'];
}

foreach ($candidates as $cand) {
    $try_data = $cand['dir'] . '/data';
    if ((is_dir($try_data) || @mkdir($try_data, 0755, true)) && @is_writable($try_data)) {
        $probe = $try_data . '/.write_probe';
        if (@file_put_contents($probe, 'ok') !== false) {
            @unlink($probe);
            $STORAGE_ROOT = $cand['dir'];
            $STORAGE_MODE = $cand['mode'];
            break;
        }
    }
}

$DATA_DIR = $STORAGE_ROOT . '/data';
$UPLOAD_DIR = $STORAGE_ROOT . '/uploads';
$STATEMENTS_DIR = $UPLOAD_DIR . '/statements';
$BILLS_DIR = $UPLOAD_DIR . '/bills';
$DB_PATH = $DATA_DIR . '/accounts.db';
$SECRET_FILE = $DATA_DIR . '/.jwt_secret';

foreach ([$STORAGE_ROOT, $DATA_DIR, $UPLOAD_DIR, $STATEMENTS_DIR, $BILLS_DIR] as $dir) {
    if (!is_dir($dir)) {
        @mkdir($dir, 0755, true);
    }
}
if ($STORAGE_ROOT !== $BASE_DIR && !file_exists($STORAGE_ROOT . '/.htaccess')) {
    @file_put_contents($STORAGE_ROOT . '/.htaccess', "Require all denied\n");
}

// Auto-migrate existing DB & uploads out of public_html into persistent storage if switching on upgrade
if ($STORAGE_ROOT !== $BASE_DIR && !file_exists($DB_PATH) && file_exists($BASE_DIR . '/data/accounts.db')) {
    @copy($BASE_DIR . '/data/accounts.db', $DB_PATH);
    if (file_exists($BASE_DIR . '/data/.jwt_secret') && !file_exists($SECRET_FILE)) {
        @copy($BASE_DIR . '/data/.jwt_secret', $SECRET_FILE);
    }
    foreach (['statements' => $STATEMENTS_DIR, 'bills' => $BILLS_DIR] as $sub => $dest_dir) {
        $src_dir = $BASE_DIR . '/uploads/' . $sub;
        if (is_dir($src_dir)) {
            foreach (@scandir($src_dir) ?: [] as $fn) {
                if ($fn === '.' || $fn === '..') continue;
                $src_f = $src_dir . '/' . $fn;
                $dst_f = $dest_dir . '/' . $fn;
                if (is_file($src_f) && !file_exists($dst_f)) {
                    @copy($src_f, $dst_f);
                }
            }
        }
    }
}

function send_cors_headers(): void {
    header('Access-Control-Allow-Origin: *');
    header('Access-Control-Allow-Methods: GET, POST, PATCH, PUT, DELETE, OPTIONS');
    header('Access-Control-Allow-Headers: Content-Type, Authorization');
}

function json_out($data, int $status = 200): void {
    send_cors_headers();
    http_response_code($status);
    header('Content-Type: application/json; charset=utf-8');
    echo json_encode($data, JSON_UNESCAPED_UNICODE);
    exit;
}

function json_err(string $detail, int $status = 400): void {
    json_out(['detail' => $detail], $status);
}

send_cors_headers();
if (($_SERVER['REQUEST_METHOD'] ?? 'GET') === 'OPTIONS') {
    http_response_code(200);
    exit;
}

function utc_now(): string {
    return gmdate('Y-m-d\TH:i:s\Z');
}

function get_jwt_secret(string $secret_file): string {
    $env_secret = getenv('APP_SECRET_KEY') ?: '';
    if ($env_secret !== '' && $env_secret !== 'change-this-to-a-long-random-secret-string') {
        return $env_secret;
    }
    if (file_exists($secret_file)) {
        $val = trim((string)file_get_contents($secret_file));
        if ($val !== '') return $val;
    }
    $generated = bin2hex(random_bytes(32));
    @file_put_contents($secret_file, $generated);
    return $generated;
}

function b64url_encode(string $data): string {
    return rtrim(strtr(base64_encode($data), '+/', '-_'), '=');
}

function b64url_decode(string $data): string {
    $pad = strlen($data) % 4;
    if ($pad > 0) $data .= str_repeat('=', 4 - $pad);
    return (string)base64_decode(strtr($data, '-_', '+/'));
}

function create_jwt(int $user_id, string $email, string $role, string $secret): string {
    $now = time();
    $header = b64url_encode(json_encode(['alg' => 'HS256', 'typ' => 'JWT']));
    $payload = b64url_encode(json_encode([
        'sub' => (string)$user_id,
        'email' => $email,
        'role' => $role,
        'iat' => $now,
        'exp' => $now + 86400 * 7,
    ]));
    $sig = b64url_encode(hash_hmac('sha256', "$header.$payload", $secret, true));
    return "$header.$payload.$sig";
}

function decode_jwt(string $token, string $secret): array {
    $parts = explode('.', $token);
    if (count($parts) !== 3) json_err('Invalid session token', 401);
    [$h, $p, $s] = $parts;
    $expected = b64url_encode(hash_hmac('sha256', "$h.$p", $secret, true));
    if (!hash_equals($expected, $s)) json_err('Invalid session signature', 401);
    $payload = json_decode(b64url_decode($p), true);
    if (!is_array($payload) || ($payload['exp'] ?? 0) < time()) {
        json_err('Session expired, please sign in again', 401);
    }
    return $payload;
}

function get_db(string $db_path): PDO {
    $pdo = new PDO('sqlite:' . $db_path);
    $pdo->setAttribute(PDO::ATTR_ERRMODE, PDO::ERRMODE_EXCEPTION);
    $pdo->setAttribute(PDO::ATTR_DEFAULT_FETCH_MODE, PDO::FETCH_ASSOC);
    $pdo->exec('PRAGMA foreign_keys = ON;');
    $pdo->exec('PRAGMA journal_mode = WAL;');
    init_schema($pdo);
    return $pdo;
}

function init_schema(PDO $pdo): void {
    $pdo->exec("
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            email TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'member',
            status TEXT NOT NULL DEFAULT 'pending',
            allowed_account_ids TEXT,
            created_at TEXT NOT NULL,
            approved_by INTEGER,
            approved_at TEXT
        );
        CREATE TABLE IF NOT EXISTS companies (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE NOT NULL,
            code TEXT,
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS projects (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            company_id INTEGER REFERENCES companies(id) ON DELETE SET NULL,
            name TEXT NOT NULL,
            code TEXT,
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS expense_types (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE NOT NULL,
            kind TEXT NOT NULL DEFAULT 'expense',
            is_active INTEGER NOT NULL DEFAULT 1
        );
        CREATE TABLE IF NOT EXISTS bank_accounts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_name TEXT NOT NULL,
            bank_name TEXT NOT NULL,
            account_number_last4 TEXT,
            account_kind TEXT NOT NULL DEFAULT 'bank_account',
            account_scope TEXT NOT NULL DEFAULT 'mixed',
            default_company_id INTEGER REFERENCES companies(id) ON DELETE SET NULL,
            currency TEXT NOT NULL DEFAULT 'INR',
            created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS statements (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            bank_account_id INTEGER NOT NULL REFERENCES bank_accounts(id) ON DELETE CASCADE,
            filename TEXT NOT NULL,
            stored_path TEXT NOT NULL,
            file_type TEXT NOT NULL,
            file_hash TEXT,
            period_start TEXT,
            period_end TEXT,
            total_rows INTEGER NOT NULL DEFAULT 0,
            imported_rows INTEGER NOT NULL DEFAULT 0,
            duplicate_rows INTEGER NOT NULL DEFAULT 0,
            cross_duplicate_rows INTEGER NOT NULL DEFAULT 0,
            drive_file_id TEXT,
            drive_file_url TEXT,
            uploaded_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
            uploaded_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS transactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            statement_id INTEGER NOT NULL REFERENCES statements(id) ON DELETE CASCADE,
            bank_account_id INTEGER NOT NULL REFERENCES bank_accounts(id) ON DELETE CASCADE,
            source_kind TEXT NOT NULL DEFAULT 'bank_account',
            merged_sources TEXT,
            txn_date TEXT NOT NULL,
            value_date TEXT,
            raw_narration TEXT NOT NULL,
            direction TEXT NOT NULL,
            amount REAL NOT NULL,
            original_currency TEXT NOT NULL DEFAULT 'INR',
            original_amount REAL,
            exchange_rate REAL DEFAULT 1.0,
            closing_balance REAL,
            reference_no TEXT,
            upi_id TEXT,
            extracted_payee TEXT,
            detected_mode TEXT,
            extra_metadata_json TEXT,
            dedup_hash TEXT UNIQUE NOT NULL,
            tag_status TEXT NOT NULL DEFAULT 'untagged',
            classification TEXT NOT NULL DEFAULT 'company_expense',
            company_id INTEGER REFERENCES companies(id) ON DELETE SET NULL,
            company_name TEXT,
            project_id INTEGER REFERENCES projects(id) ON DELETE SET NULL,
            project_name TEXT,
            expense_type TEXT,
            description TEXT,
            payment_mode TEXT,
            bill_available INTEGER NOT NULL DEFAULT 0,
            bill_number TEXT,
            bill_file_path TEXT,
            bill_drive_url TEXT,
            notes TEXT,
            tagged_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
            tagged_at TEXT,
            synced_to_sheet INTEGER NOT NULL DEFAULT 0,
            synced_at TEXT,
            emi_component TEXT,
            emi_plan TEXT,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS tagging_rules (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            match_pattern TEXT NOT NULL,
            classification TEXT NOT NULL DEFAULT 'company_expense',
            company_id INTEGER REFERENCES companies(id) ON DELETE SET NULL,
            project_id INTEGER REFERENCES projects(id) ON DELETE SET NULL,
            expense_type TEXT,
            default_description TEXT,
            payment_mode TEXT,
            bill_available INTEGER NOT NULL DEFAULT 0,
            created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS app_settings (
            key TEXT PRIMARY KEY,
            value TEXT
        );
        CREATE TABLE IF NOT EXISTS audit_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            user_email TEXT,
            action TEXT NOT NULL,
            details TEXT,
            created_at TEXT NOT NULL
        );
    ");

    $defaults = [
        ['Vendor / Supplier Payment', 'expense'],
        ['Travel & Conveyance', 'expense'],
        ['Office Supplies & Admin', 'expense'],
        ['Software & Subscriptions', 'expense'],
        ['Salary / Payroll / Wages', 'expense'],
        ['Contractor / Freelancer', 'expense'],
        ['Marketing & Advertising', 'expense'],
        ['Rent & Utilities', 'expense'],
        ['Food & Hospitality', 'expense'],
        ['Fuel & Logistics', 'expense'],
        ['Equipment & Assets', 'expense'],
        ['Taxes / GST / Compliance', 'expense'],
        ['Bank Charges & Interest', 'expense'],
        ['EMI Principal Repayment', 'expense'],
        ['EMI Interest / Extra', 'expense'],
        ['Client Receipt / Revenue', 'income'],
        ['Capital / Loan / Refund', 'income'],
        ['Personal Expense', 'personal'],
        ['Self / Contra Transfer', 'transfer'],
    ];
    $stmt = $pdo->prepare('INSERT OR IGNORE INTO expense_types (name, kind, is_active) VALUES (?, ?, 1)');
    foreach ($defaults as $d) $stmt->execute($d);

    $now = utc_now();
    if ((int)$pdo->query('SELECT COUNT(*) FROM companies')->fetchColumn() === 0) {
        $pdo->prepare('INSERT INTO companies (name, code, is_active, created_at) VALUES (?, ?, 1, ?)')->execute(['Main Company', 'MAIN', $now]);
    }
    if ((int)$pdo->query('SELECT COUNT(*) FROM projects')->fetchColumn() === 0) {
        $pdo->prepare('INSERT INTO projects (company_id, name, code, is_active, created_at) VALUES (NULL, ?, ?, 1, ?)')->execute(['General Operations', 'GEN', $now]);
    }
    $settings = [
        'organization_name' => 'Company Accounts Hub',
        'currency_symbol' => '₹',
        'google_sync_mode' => 'apps_script',
        'google_drive_folder_id' => DEFAULT_DRIVE_FOLDER_ID,
        'google_spreadsheet_id' => DEFAULT_SPREADSHEET_ID,
        'apps_script_url' => DEFAULT_APPS_SCRIPT_URL,
        'apps_script_secret' => '',
        'service_account_json' => '',
        'last_sync_at' => '',
        'last_sync_status' => '',
    ];
    $sStmt = $pdo->prepare('INSERT OR IGNORE INTO app_settings (key, value) VALUES (?, ?)');
    foreach ($settings as $k => $v) $sStmt->execute([$k, $v]);
    $pdo->prepare("UPDATE app_settings SET value = ? WHERE key = 'google_drive_folder_id' AND (value IS NULL OR TRIM(value) = '')")
        ->execute([DEFAULT_DRIVE_FOLDER_ID]);
    $pdo->prepare("UPDATE app_settings SET value = ? WHERE key = 'google_spreadsheet_id' AND (value IS NULL OR TRIM(value) = '')")
        ->execute([DEFAULT_SPREADSHEET_ID]);
    $pdo->prepare("UPDATE app_settings SET value = ? WHERE key = 'apps_script_url' AND (value IS NULL OR TRIM(value) = '')")
        ->execute([DEFAULT_APPS_SCRIPT_URL]);

    // Safe column migrations for existing Hostinger SQLite databases
    $txnCols = [];
    foreach ($pdo->query('PRAGMA table_info(transactions)')->fetchAll() as $ci) $txnCols[$ci['name']] = true;
    if (!isset($txnCols['emi_component'])) $pdo->exec('ALTER TABLE transactions ADD COLUMN emi_component TEXT');
    if (!isset($txnCols['emi_plan'])) $pdo->exec('ALTER TABLE transactions ADD COLUMN emi_plan TEXT');
}

function detect_emi_details_php(string $narration, string $account_kind = 'bank_account'): array {
    $text = trim((string)preg_replace('/\s+/', ' ', $narration));
    $upper = strtoupper($text);
    if ($text === '') {
        return ['emi_component' => null, 'emi_plan' => null, 'auto_expense_type' => null, 'auto_description' => null];
    }

    $plan_label = null;
    if (preg_match('/\b(?:INST(?:ALL?MENT)?|EMI)?\s*[-:#]?\s*(\d{1,2})\s*(?:\/|OF)\s*(\d{1,2})\b/i', $upper, $m)) {
        $plan_label = 'EMI ' . $m[1] . '/' . $m[2];
    }
    $is_emi_ctx = (bool)preg_match('/\b(SMARTEMI|INSTANT\s*EMI|FLEXIPAY|MERCHANT\s*EMI|OFFUS\s*EMI|IPAY\s*EMI|EASYEMI|LOAN\s*ON\s*CARD|EMI)\b/i', $upper);

    if (preg_match('/\b(IGST|CGST|SGST|UTGST|SERVICE\s*TAX)\b|\bGST\s*(?:@|ON\b|CHARGES?|AMOUNT|FEE)|\bON\s+(?:EMI|INT(?:EREST)?|MARKUP|FEE)\b.*\bGST\b|\bTAX\s+ON\s+(?:EMI|INTEREST)\b/i', $upper)) {
        if ($account_kind === 'credit_card' || $is_emi_ctx || preg_match('/\b(IGST|CGST|SGST|INTEREST|MARKUP|FEE)\b/i', $upper)) {
            return [
                'emi_component' => 'tax',
                'emi_plan' => $plan_label ?: 'GST / IGST',
                'auto_expense_type' => 'Taxes / GST / Compliance',
                'auto_description' => 'Tax / GST on Card EMI — ' . substr($text, 0, 70),
            ];
        }
    }

    if (strpos($upper, "INT'L") === false && strpos($upper, 'INTL ') === false &&
        preg_match('/\b(?:INT(?:EREST)?\s*(?:AMT|AMOUNT|COMPONENT|CHARGES?|ON\s*EMI)|FINANCE\s*CHARGES?)\b|(?:SMARTEMI|INSTANT\s*EMI|FLEXIPAY|MERCHANT\s*EMI|LOAN\s*ON\s*CARD|EMI)\b.*\bINT(?:EREST)?\b/i', $upper)) {
        return [
            'emi_component' => 'interest',
            'emi_plan' => $plan_label ?: 'EMI Interest',
            'auto_expense_type' => 'EMI Interest / Extra',
            'auto_description' => 'EMI Extra / Interest (' . ($plan_label ?: 'Card') . ') — ' . substr($text, 0, 65),
        ];
    }

    if (preg_match('/\b(?:PRIN(?:CIPAL)?\s*(?:AMT|AMOUNT|COMPONENT)?)\b|(?:SMARTEMI|INSTANT\s*EMI|FLEXIPAY|MERCHANT\s*EMI|OFFUS\s*EMI|IPAY\s*EMI|EASYEMI|LOAN\s*ON\s*CARD)\b|\bEMI\b.*\b(?:INSTALLMENT|INSTALMENT|DEBIT|PRINCIPAL|REPAYMENT)\b/i', $upper)
        || ($is_emi_ctx && $plan_label !== null)) {
        if ($account_kind === 'credit_card' || $is_emi_ctx) {
            return [
                'emi_component' => 'principal',
                'emi_plan' => $plan_label ?: 'EMI Principal',
                'auto_expense_type' => 'EMI Principal Repayment',
                'auto_description' => 'EMI Principal (' . ($plan_label ?: 'Card EMI') . ') — ' . substr($text, 0, 65),
            ];
        }
    }

    if (preg_match('/\b(LATE\s*PAYMENT\s*FEE|OVERLIMIT\s*FEE|CONVERSION\s*FEE|PROCESSING\s*FEE|FORECLOSURE\s*FEE|PRECLOSURE\s*FEE|ANNUAL\s*FEE|RENEWAL\s*FEE|JOINING\s*FEE|MARKUP\s*FEE|FOREX\s*MARKUP|CURRENCY\s*CONVERSION\s*FEE|CASH\s*ADVANCE\s*FEE|FUEL\s*SURCHARGE|RAILWAY\s*SURCHARGE|PENALTY\s*CHARGES?|CARD\s*CHARGES?)\b/i', $upper)) {
        return [
            'emi_component' => 'charges',
            'emi_plan' => 'Card Fee / Charge',
            'auto_expense_type' => 'Bank Charges & Interest',
            'auto_description' => 'Card Fee / Charge — ' . substr($text, 0, 70),
        ];
    }

    return ['emi_component' => null, 'emi_plan' => null, 'auto_expense_type' => null, 'auto_description' => null];
}

function backup_table_names(): array {
    return ['users', 'companies', 'projects', 'expense_types', 'bank_accounts', 'statements', 'transactions', 'tagging_rules', 'app_settings'];
}

function export_backup_snapshot_php(PDO $pdo): array {
    $tables = [];
    foreach (backup_table_names() as $tbl) {
        $tables[$tbl] = $pdo->query("SELECT * FROM $tbl")->fetchAll();
    }
    return [
        'schema_version' => 1,
        'exported_at' => utc_now(),
        'tables' => $tables,
    ];
}

function restore_backup_snapshot_php(PDO $pdo, array $snap): array {
    $tables = $snap['tables'] ?? null;
    if (!is_array($tables)) json_err('Invalid backup snapshot: missing tables.');
    $restored = [];
    $pdo->exec('PRAGMA foreign_keys = OFF');
    try {
        foreach (backup_table_names() as $tbl) {
            $rows = $tables[$tbl] ?? [];
            if (!is_array($rows) || empty($rows)) {
                $restored[$tbl] = 0;
                continue;
            }
            $cols_info = $pdo->query("PRAGMA table_info($tbl)")->fetchAll();
            $valid_cols = [];
            foreach ($cols_info as $ci) $valid_cols[$ci['name']] = true;
            $count = 0;
            foreach ($rows as $row) {
                if (!is_array($row)) continue;
                $cols = [];
                $vals = [];
                foreach ($row as $k => $v) {
                    if (isset($valid_cols[$k])) {
                        $cols[] = $k;
                        $vals[] = $v;
                    }
                }
                if (empty($cols)) continue;
                $phs = implode(', ', array_fill(0, count($cols), '?'));
                $col_sql = implode(', ', $cols);
                $st = $pdo->prepare("INSERT OR REPLACE INTO $tbl ($col_sql) VALUES ($phs)");
                $st->execute($vals);
                $count++;
            }
            $restored[$tbl] = $count;
        }
    } finally {
        $pdo->exec('PRAGMA foreign_keys = ON');
    }
    return ['ok' => true, 'restored' => $restored];
}

function log_audit(PDO $pdo, ?int $uid, ?string $email, string $action, string $details = ''): void {
    $pdo->prepare('INSERT INTO audit_logs (user_id, user_email, action, details, created_at) VALUES (?, ?, ?, ?, ?)')
        ->execute([$uid, $email, $action, $details, utc_now()]);
}

function get_json_body(): array {
    $raw = file_get_contents('php://input');
    if (!$raw) return [];
    $data = json_decode($raw, true);
    return is_array($data) ? $data : [];
}

function get_auth_header(): string {
    if (!empty($_SERVER['HTTP_AUTHORIZATION'])) return (string)$_SERVER['HTTP_AUTHORIZATION'];
    if (!empty($_SERVER['REDIRECT_HTTP_AUTHORIZATION'])) return (string)$_SERVER['REDIRECT_HTTP_AUTHORIZATION'];
    if (function_exists('getallheaders')) {
        foreach (getallheaders() as $k => $v) {
            if (strtolower($k) === 'authorization') return (string)$v;
        }
    }
    return '';
}

function require_user(PDO $pdo, string $secret, bool $must_be_active = true, bool $must_be_admin = false): array {
    $hdr = get_auth_header();
    if (stripos($hdr, 'Bearer ') !== 0) json_err('Authentication required', 401);
    $token = trim(substr($hdr, 7));
    $payload = decode_jwt($token, $secret);
    $stmt = $pdo->prepare('SELECT id, name, email, role, status, allowed_account_ids, created_at, approved_at FROM users WHERE id = ?');
    $stmt->execute([(int)$payload['sub']]);
    $user = $stmt->fetch();
    if (!$user) json_err('User not found', 401);
    $user['id'] = (int)$user['id'];
    $user['allowed_accounts'] = $user['allowed_account_ids'] ? json_decode($user['allowed_account_ids'], true) : null;
    if ($must_be_active && $user['status'] !== 'active') {
        json_err("Account status is '{$user['status']}'. Admin authorization is required.", 403);
    }
    if ($must_be_admin && $user['role'] !== 'admin') {
        json_err('Admin privileges required', 403);
    }
    return $user;
}

function can_access_account(array $user, int $acc_id): bool {
    if ($user['role'] === 'admin') return true;
    if ($user['allowed_accounts'] === null) return true;
    return in_array($acc_id, $user['allowed_accounts'], true);
}

function bucket_label(?string $cls): string {
    $map = [
        'company_expense' => 'Paid for Company Expense',
        'business' => 'Paid for Company Expense',
        'brother_advance' => 'Gave Brother for Company Expense',
        'personal' => 'Personal Expense',
        'transfer' => 'Income / Self Transfer',
    ];
    return $map[strtolower($cls ?: 'company_expense')] ?? 'Paid for Company Expense';
}

function build_summary_data(PDO $pdo, array $filters, ?array $allowed_accounts): array {
    $clauses = ['1=1'];
    $params = [];
    if ($allowed_accounts !== null) {
        if (empty($allowed_accounts)) {
            return ['overview' => ['total_count' => 0, 'tagged_count' => 0, 'untagged_count' => 0], 'by_bucket' => [], 'by_company' => [], 'by_project' => [], 'by_expense_type' => [], 'by_payment_mode' => [], 'by_month' => [], 'by_account' => [], 'by_card' => [], 'cc_bill_payments' => []];
        }
        $ph = implode(',', array_fill(0, count($allowed_accounts), '?'));
        $clauses[] = "t.bank_account_id IN ($ph)";
        $params = array_merge($params, $allowed_accounts);
    }
    $scope = $filters['scope'] ?? 'all';
    if ($scope === 'company') $clauses[] = "t.classification IN ('company_expense', 'brother_advance', 'business')";
    elseif ($scope === 'personal') $clauses[] = "t.classification = 'personal'";
    elseif ($scope === 'credit_card') $clauses[] = "b.account_kind = 'credit_card'";

    if (!empty($filters['bank_account_id'])) { $clauses[] = 't.bank_account_id = ?'; $params[] = (int)$filters['bank_account_id']; }
    if (!empty($filters['company_id'])) { $clauses[] = 't.company_id = ?'; $params[] = (int)$filters['company_id']; }
    if (!empty($filters['date_from'])) { $clauses[] = 't.txn_date >= ?'; $params[] = $filters['date_from']; }
    if (!empty($filters['date_to'])) { $clauses[] = 't.txn_date <= ?'; $params[] = $filters['date_to']; }

    $where = implode(' AND ', $clauses);
    $st = $pdo->prepare("
        SELECT
            COUNT(*) AS total_count,
            SUM(CASE WHEN t.tag_status = 'tagged' THEN 1 ELSE 0 END) AS tagged_count,
            SUM(CASE WHEN t.tag_status = 'untagged' THEN 1 ELSE 0 END) AS untagged_count,
            SUM(CASE WHEN t.tag_status = 'skipped' THEN 1 ELSE 0 END) AS skipped_count,
            COALESCE(SUM(CASE WHEN t.direction = 'CREDIT' THEN t.amount ELSE 0 END), 0) AS total_credits,
            COALESCE(SUM(CASE WHEN t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS total_debits,
            COALESCE(SUM(CASE WHEN t.classification IN ('company_expense', 'business') AND t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS company_expense_debits,
            COALESCE(SUM(CASE WHEN t.classification IN ('company_expense', 'business') AND t.direction = 'CREDIT' THEN t.amount ELSE 0 END), 0) AS company_expense_credits,
            SUM(CASE WHEN t.classification IN ('company_expense', 'business') AND t.tag_status = 'tagged' THEN 1 ELSE 0 END) AS company_expense_count,
            COALESCE(SUM(CASE WHEN t.classification = 'brother_advance' AND t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS brother_advance_debits,
            COALESCE(SUM(CASE WHEN t.classification = 'brother_advance' AND t.direction = 'CREDIT' THEN t.amount ELSE 0 END), 0) AS brother_advance_credits,
            SUM(CASE WHEN t.classification = 'brother_advance' AND t.tag_status = 'tagged' THEN 1 ELSE 0 END) AS brother_advance_count,
            COALESCE(SUM(CASE WHEN t.classification IN ('company_expense', 'brother_advance', 'business') AND t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS business_debits,
            COALESCE(SUM(CASE WHEN t.classification IN ('company_expense', 'brother_advance', 'business') AND t.direction = 'CREDIT' THEN t.amount ELSE 0 END), 0) AS business_credits,
            COALESCE(SUM(CASE WHEN t.classification = 'personal' AND t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS personal_debits,
            COALESCE(SUM(CASE WHEN t.classification = 'personal' AND t.direction = 'CREDIT' THEN t.amount ELSE 0 END), 0) AS personal_credits,
            SUM(CASE WHEN t.classification = 'personal' AND t.tag_status = 'tagged' THEN 1 ELSE 0 END) AS personal_count,
            COALESCE(SUM(CASE WHEN t.classification = 'transfer' THEN t.amount ELSE 0 END), 0) AS transfer_volume,
            SUM(CASE WHEN t.tag_status = 'tagged' AND t.bill_available = 1 THEN 1 ELSE 0 END) AS bills_available_count,
            SUM(CASE WHEN t.tag_status = 'tagged' AND t.classification IN ('company_expense', 'brother_advance', 'business') AND t.direction = 'DEBIT' AND t.bill_available = 0 THEN 1 ELSE 0 END) AS business_bills_missing_count,
            COALESCE(SUM(CASE WHEN t.tag_status = 'tagged' AND t.classification IN ('company_expense', 'brother_advance', 'business') AND t.direction = 'DEBIT' AND t.bill_available = 0 THEN t.amount ELSE 0 END), 0) AS business_bills_missing_amount
        FROM transactions t
        JOIN bank_accounts b ON b.id = t.bank_account_id
        WHERE $where
    ");
    $st->execute($params);
    $overview = $st->fetch() ?: [];
    $overview['net_cashflow'] = round((float)($overview['total_credits'] ?? 0) - (float)($overview['total_debits'] ?? 0), 2);

    $q = function (string $sql) use ($pdo, $params): array {
        $s = $pdo->prepare($sql);
        $s->execute($params);
        return $s->fetchAll();
    };

    $by_bucket = $q("
        SELECT CASE WHEN t.classification = 'business' THEN 'company_expense' ELSE t.classification END AS bucket,
               COUNT(*) AS txn_count,
               COALESCE(SUM(CASE WHEN t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS total_debit,
               COALESCE(SUM(CASE WHEN t.direction = 'CREDIT' THEN t.amount ELSE 0 END), 0) AS total_credit,
               SUM(CASE WHEN t.direction = 'DEBIT' AND t.bill_available = 1 AND t.tag_status = 'tagged' THEN 1 ELSE 0 END) AS bills_yes,
               SUM(CASE WHEN t.direction = 'DEBIT' AND t.bill_available = 0 AND t.tag_status = 'tagged' THEN 1 ELSE 0 END) AS bills_no
        FROM transactions t JOIN bank_accounts b ON b.id = t.bank_account_id
        WHERE $where GROUP BY bucket ORDER BY total_debit DESC
    ");
    foreach ($by_bucket as &$b) $b['label'] = bucket_label($b['bucket']);

    $by_company = $q("
        SELECT COALESCE(t.company_name, CASE WHEN t.classification = 'personal' THEN 'Personal' ELSE 'Unassigned' END) AS company_name,
               CASE WHEN t.classification = 'business' THEN 'company_expense' ELSE t.classification END AS classification,
               COUNT(*) AS txn_count,
               COALESCE(SUM(CASE WHEN t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS total_debit,
               COALESCE(SUM(CASE WHEN t.direction = 'CREDIT' THEN t.amount ELSE 0 END), 0) AS total_credit,
               SUM(CASE WHEN t.direction = 'DEBIT' AND t.bill_available = 0 AND t.tag_status = 'tagged' THEN 1 ELSE 0 END) AS missing_bills
        FROM transactions t JOIN bank_accounts b ON b.id = t.bank_account_id
        WHERE $where GROUP BY company_name, classification ORDER BY total_debit DESC
    ");

    $by_project = $q("
        SELECT COALESCE(t.company_name, 'Personal / Unassigned') AS company_name,
               COALESCE(t.project_name, 'General / Unassigned') AS project_name,
               COUNT(*) AS txn_count,
               COALESCE(SUM(CASE WHEN t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS total_debit,
               COALESCE(SUM(CASE WHEN t.direction = 'CREDIT' THEN t.amount ELSE 0 END), 0) AS total_credit
        FROM transactions t JOIN bank_accounts b ON b.id = t.bank_account_id
        WHERE $where AND t.tag_status = 'tagged' GROUP BY company_name, project_name ORDER BY total_debit DESC
    ");

    $by_expense_type = $q("
        SELECT COALESCE(t.expense_type, 'Untagged') AS expense_type,
               COUNT(*) AS txn_count,
               COALESCE(SUM(CASE WHEN t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS total_debit,
               COALESCE(SUM(CASE WHEN t.direction = 'CREDIT' THEN t.amount ELSE 0 END), 0) AS total_credit,
               COALESCE(SUM(CASE WHEN t.payment_mode = 'UPI' AND t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS upi_debit,
               COALESCE(SUM(CASE WHEN t.payment_mode = 'Cash' AND t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS cash_debit
        FROM transactions t JOIN bank_accounts b ON b.id = t.bank_account_id
        WHERE $where GROUP BY expense_type ORDER BY total_debit DESC
    ");

    $by_payment_mode = $q("
        SELECT COALESCE(t.payment_mode, t.detected_mode, 'Other') AS payment_mode,
               COUNT(*) AS txn_count,
               COALESCE(SUM(CASE WHEN t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS total_debit,
               COALESCE(SUM(CASE WHEN t.direction = 'CREDIT' THEN t.amount ELSE 0 END), 0) AS total_credit
        FROM transactions t JOIN bank_accounts b ON b.id = t.bank_account_id
        WHERE $where GROUP BY payment_mode ORDER BY total_debit DESC
    ");

    $by_month = $q("
        SELECT SUBSTR(t.txn_date, 1, 7) AS month,
               COALESCE(SUM(CASE WHEN t.classification IN ('company_expense', 'business') AND t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS company_expense_debit,
               COALESCE(SUM(CASE WHEN t.classification = 'brother_advance' AND t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS brother_advance_debit,
               COALESCE(SUM(CASE WHEN t.classification IN ('company_expense', 'brother_advance', 'business') AND t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS business_debit,
               COALESCE(SUM(CASE WHEN t.classification IN ('company_expense', 'brother_advance', 'business') AND t.direction = 'CREDIT' THEN t.amount ELSE 0 END), 0) AS business_credit,
               COALESCE(SUM(CASE WHEN t.classification = 'personal' AND t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS personal_debit,
               COALESCE(SUM(CASE WHEN t.classification = 'personal' AND t.direction = 'CREDIT' THEN t.amount ELSE 0 END), 0) AS personal_credit,
               COUNT(*) AS txn_count
        FROM transactions t JOIN bank_accounts b ON b.id = t.bank_account_id
        WHERE $where GROUP BY month ORDER BY month ASC
    ");

    $acc_clauses = ['1=1'];
    $acc_params = [];
    if (!empty($filters['date_from'])) { $acc_clauses[] = 't.txn_date >= ?'; $acc_params[] = $filters['date_from']; }
    if (!empty($filters['date_to'])) { $acc_clauses[] = 't.txn_date <= ?'; $acc_params[] = $filters['date_to']; }
    $acc_where = implode(' AND ', $acc_clauses);
    $accStmt = $pdo->prepare("
        SELECT b.id AS bank_account_id, b.account_name, b.bank_name, b.account_kind, b.account_scope, b.account_number_last4,
               COUNT(t.id) AS txn_count,
               SUM(CASE WHEN t.tag_status = 'untagged' THEN 1 ELSE 0 END) AS untagged_count,
               COALESCE(SUM(CASE WHEN t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS total_debit,
               COALESCE(SUM(CASE WHEN t.direction = 'CREDIT' THEN t.amount ELSE 0 END), 0) AS total_credit,
               COALESCE(SUM(CASE WHEN t.classification IN ('company_expense', 'business') AND t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS company_spend,
               COALESCE(SUM(CASE WHEN t.classification = 'brother_advance' AND t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS brother_spend,
               COALESCE(SUM(CASE WHEN t.classification = 'personal' AND t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS personal_spend,
               COALESCE(SUM(CASE WHEN t.classification = 'transfer' AND t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS cc_bills_or_transfers_paid
        FROM bank_accounts b
        LEFT JOIN transactions t ON t.bank_account_id = b.id AND ($acc_where)
        GROUP BY b.id ORDER BY b.id ASC
    ");
    $accStmt->execute($acc_params);
    $by_account = $accStmt->fetchAll();
    $by_card = array_values(array_filter($by_account, function ($a) { return ($a['account_kind'] ?? '') === 'credit_card'; }));

    $cc_bills = $q("
        SELECT t.id, t.txn_date, t.amount, t.raw_narration, t.description, t.payment_mode,
               t.direction, t.classification, b.account_name, b.bank_name, b.account_kind
        FROM transactions t JOIN bank_accounts b ON b.id = t.bank_account_id
        WHERE $where AND (
            (t.direction = 'DEBIT' AND t.classification = 'transfer')
            OR (b.account_kind = 'credit_card' AND t.direction = 'CREDIT' AND (
                UPPER(t.raw_narration) LIKE '%PAYMENT%' OR UPPER(t.raw_narration) LIKE '%CRED%'
                OR UPPER(t.raw_narration) LIKE '%BBPS%' OR UPPER(t.raw_narration) LIKE '%AUTOPAY%'
                OR UPPER(t.raw_narration) LIKE '%BILLDESK%' OR t.classification = 'transfer'
            ))
        )
        ORDER BY t.txn_date DESC, t.id DESC LIMIT 80
    ");

    $card_repayments = $cc_bills;
    if ($scope === 'credit_card') {
        $card_repayments = $pdo->query("
            SELECT t.id, t.txn_date, t.amount, t.raw_narration, t.description, t.payment_mode,
                   t.direction, t.classification, b.account_name, b.bank_name, b.account_kind
            FROM transactions t JOIN bank_accounts b ON b.id = t.bank_account_id
            WHERE (t.direction = 'DEBIT' AND t.classification = 'transfer')
               OR (b.account_kind = 'credit_card' AND t.direction = 'CREDIT' AND (
                    UPPER(t.raw_narration) LIKE '%PAYMENT%' OR UPPER(t.raw_narration) LIKE '%CRED%'
                    OR UPPER(t.raw_narration) LIKE '%BBPS%' OR UPPER(t.raw_narration) LIKE '%AUTOPAY%'
                    OR t.classification = 'transfer'
               ))
            ORDER BY t.txn_date DESC, t.id DESC LIMIT 80
        ")->fetchAll();
    }

    $emi_rows = $q("
        SELECT t.id, t.txn_date, t.amount, t.direction, t.raw_narration, t.description,
               t.expense_type, t.classification, t.tag_status, t.emi_component, t.emi_plan,
               t.bank_account_id, b.account_name, b.bank_name, b.account_kind
        FROM transactions t JOIN bank_accounts b ON b.id = t.bank_account_id
        WHERE $where AND t.emi_component IN ('principal', 'interest', 'tax', 'charges')
        ORDER BY t.txn_date DESC, t.id DESC LIMIT 250
    ");

    $emi_buckets = [
        'principal' => ['count' => 0, 'amount' => 0.0],
        'interest' => ['count' => 0, 'amount' => 0.0],
        'tax' => ['count' => 0, 'amount' => 0.0],
        'charges' => ['count' => 0, 'amount' => 0.0],
    ];
    foreach ($emi_rows as $er) {
        $c = $er['emi_component'] ?? '';
        if (isset($emi_buckets[$c]) && ($er['direction'] ?? '') === 'DEBIT') {
            $emi_buckets[$c]['count']++;
            $emi_buckets[$c]['amount'] = round($emi_buckets[$c]['amount'] + (float)($er['amount'] ?? 0), 2);
        }
    }
    $emi_summary = [
        'principal' => $emi_buckets['principal'],
        'interest' => $emi_buckets['interest'],
        'tax' => $emi_buckets['tax'],
        'charges' => $emi_buckets['charges'],
        'total_count' => $emi_buckets['principal']['count'] + $emi_buckets['interest']['count'] + $emi_buckets['tax']['count'] + $emi_buckets['charges']['count'],
        'total_amount' => round($emi_buckets['principal']['amount'] + $emi_buckets['interest']['amount'] + $emi_buckets['tax']['amount'] + $emi_buckets['charges']['amount'], 2),
        'items' => $emi_rows,
        'card_repayments' => $card_repayments,
    ];

    return [
        'overview' => $overview,
        'by_bucket' => $by_bucket,
        'by_company' => $by_company,
        'by_project' => $by_project,
        'by_expense_type' => $by_expense_type,
        'by_payment_mode' => $by_payment_mode,
        'by_month' => $by_month,
        'by_account' => $by_account,
        'by_card' => $by_card,
        'cc_bill_payments' => $cc_bills,
        'emi_summary' => $emi_summary,
    ];
}

// ==================== ROUTING ====================
$method = $_SERVER['REQUEST_METHOD'] ?? 'GET';
$uri_path = parse_url($_SERVER['REQUEST_URI'] ?? '/', PHP_URL_PATH) ?: '/';
$route = $_GET['route'] ?? '';
if ($route === '') {
    $pos = strpos($uri_path, '/api');
    $route = $pos !== false ? substr($uri_path, $pos + 4) : $uri_path;
}
$route = '/' . ltrim($route, '/');
if ($route === '/index.php') $route = '/';

$pdo = get_db($DB_PATH);
$secret = get_jwt_secret($SECRET_FILE);

try {
    // Health
    if ($method === 'GET' && ($route === '/health' || $route === '/')) {
        json_out([
            'ok' => true,
            'runtime' => 'php',
            'storage_mode' => $STORAGE_MODE,
            'storage_dir' => $STORAGE_ROOT,
            'drive_folder_id' => DEFAULT_DRIVE_FOLDER_ID,
        ]);
    }

    // Auth Bootstrap
    if ($method === 'GET' && $route === '/auth/bootstrap') {
        $cnt = (int)$pdo->query('SELECT COUNT(*) FROM users')->fetchColumn();
        json_out(['has_users' => $cnt > 0]);
    }

    // Register
    if ($method === 'POST' && $route === '/auth/register') {
        $b = get_json_body();
        $name = trim((string)($b['name'] ?? ''));
        $email = strtolower(trim((string)($b['email'] ?? '')));
        $pw = (string)($b['password'] ?? '');
        if (strlen($name) < 2 || strpos($email, '@') === false || strlen($pw) < 6) {
            json_err('Enter valid name, email, and password (min 6 chars).');
        }
        $exists = $pdo->prepare('SELECT id FROM users WHERE email = ?');
        $exists->execute([$email]);
        if ($exists->fetch()) json_err('An account with this email already exists.', 409);

        $is_first = ((int)$pdo->query('SELECT COUNT(*) FROM users')->fetchColumn() === 0);
        $role = $is_first ? 'admin' : 'member';
        $status = $is_first ? 'active' : 'pending';
        $now = utc_now();
        $approved_at = $is_first ? $now : null;
        $hash = password_hash($pw, PASSWORD_DEFAULT);

        $pdo->prepare('INSERT INTO users (name, email, password_hash, role, status, created_at, approved_at) VALUES (?, ?, ?, ?, ?, ?, ?)')
            ->execute([$name, $email, $hash, $role, $status, $now, $approved_at]);
        $uid = (int)$pdo->lastInsertId();
        log_audit($pdo, $uid, $email, 'user_registered', "role=$role, status=$status");

        $uStmt = $pdo->prepare('SELECT id, name, email, role, status, allowed_account_ids, created_at, approved_at FROM users WHERE id = ?');
        $uStmt->execute([$uid]);
        $user = $uStmt->fetch();
        $user['id'] = (int)$user['id'];
        $user['allowed_accounts'] = null;
        $token = create_jwt($uid, $email, $role, $secret);
        json_out([
            'token' => $token,
            'user' => $user,
            'message' => $is_first ? 'Admin account created and activated.' : 'Account created! Waiting for Admin authorization.',
        ], 201);
    }

    // Login
    if ($method === 'POST' && $route === '/auth/login') {
        $b = get_json_body();
        $email = strtolower(trim((string)($b['email'] ?? '')));
        $pw = (string)($b['password'] ?? '');
        $st = $pdo->prepare('SELECT * FROM users WHERE email = ?');
        $st->execute([$email]);
        $row = $st->fetch();
        if (!$row || !password_verify($pw, $row['password_hash'])) {
            json_err('Invalid email or password.', 401);
        }
        unset($row['password_hash']);
        $row['id'] = (int)$row['id'];
        $row['allowed_accounts'] = $row['allowed_account_ids'] ? json_decode($row['allowed_account_ids'], true) : null;
        log_audit($pdo, $row['id'], $row['email'], 'user_login', 'status=' . $row['status']);
        $token = create_jwt($row['id'], $row['email'], $row['role'], $secret);
        json_out(['token' => $token, 'user' => $row]);
    }

    // Me
    if ($method === 'GET' && $route === '/auth/me') {
        $user = require_user($pdo, $secret, false, false);
        json_out(['user' => $user]);
    }

    // Admin: list/update users
    if ($method === 'GET' && $route === '/auth/users') {
        require_user($pdo, $secret, true, true);
        $rows = $pdo->query("
            SELECT u.id, u.name, u.email, u.role, u.status, u.allowed_account_ids, u.created_at, u.approved_at,
                   a.name AS approved_by_name
            FROM users u LEFT JOIN users a ON a.id = u.approved_by
            ORDER BY CASE u.status WHEN 'pending' THEN 0 WHEN 'active' THEN 1 ELSE 2 END, u.created_at DESC
        ")->fetchAll();
        foreach ($rows as &$r) {
            $r['id'] = (int)$r['id'];
            $r['allowed_accounts'] = $r['allowed_account_ids'] ? json_decode($r['allowed_account_ids'], true) : null;
        }
        json_out(['users' => $rows]);
    }

    if ($method === 'PATCH' && preg_match('#^/auth/users/(\d+)$#', $route, $m)) {
        $admin = require_user($pdo, $secret, true, true);
        $tid = (int)$m[1];
        $b = get_json_body();
        $st = $pdo->prepare('SELECT * FROM users WHERE id = ?');
        $st->execute([$tid]);
        $target = $st->fetch();
        if (!$target) json_err('User not found.', 404);
        $new_status = $b['status'] ?? $target['status'];
        $new_role = $b['role'] ?? $target['role'];
        if ($tid === $admin['id'] && ($new_status !== 'active' || $new_role !== 'admin')) {
            json_err('Admin cannot deactivate or demote themselves.');
        }
        $approved_by = $target['approved_by'];
        $approved_at = $target['approved_at'];
        if ($new_status === 'active' && $target['status'] !== 'active') {
            $approved_by = $admin['id'];
            $approved_at = utc_now();
        }
        $pdo->prepare('UPDATE users SET status = ?, role = ?, approved_by = ?, approved_at = ? WHERE id = ?')
            ->execute([$new_status, $new_role, $approved_by, $approved_at, $tid]);
        log_audit($pdo, $admin['id'], $admin['email'], 'user_updated', "target={$target['email']}, status=$new_status, role=$new_role");
        json_out(['ok' => true]);
    }

    // Meta Options
    if ($method === 'GET' && $route === '/meta/options') {
        require_user($pdo, $secret, true, false);
        $companies = $pdo->query('SELECT * FROM companies WHERE is_active = 1 ORDER BY name ASC')->fetchAll();
        $projects = $pdo->query('SELECT p.*, c.name AS company_name FROM projects p LEFT JOIN companies c ON c.id = p.company_id WHERE p.is_active = 1 ORDER BY p.name ASC')->fetchAll();
        $expense_types = $pdo->query('SELECT * FROM expense_types WHERE is_active = 1 ORDER BY kind ASC, name ASC')->fetchAll();
        $settings = [];
        foreach ($pdo->query('SELECT key, value FROM app_settings')->fetchAll() as $r) $settings[$r['key']] = $r['value'] ?? '';
        json_out([
            'companies' => $companies,
            'projects' => $projects,
            'expense_types' => $expense_types,
            'organization_name' => $settings['organization_name'] ?? 'AccountsFlow',
            'currency_symbol' => $settings['currency_symbol'] ?? '₹',
            'last_sync_at' => $settings['last_sync_at'] ?? '',
            'last_sync_status' => $settings['last_sync_status'] ?? '',
        ]);
    }

    // Admin Masters & Settings
    if ($method === 'POST' && $route === '/admin/companies') {
        $admin = require_user($pdo, $secret, true, true);
        $b = get_json_body();
        $name = trim((string)($b['name'] ?? ''));
        $code = strtoupper(trim((string)($b['code'] ?? ''))) ?: null;
        if ($name === '') json_err('Company name required.');
        $ex = $pdo->prepare('SELECT id FROM companies WHERE LOWER(name) = LOWER(?)');
        $ex->execute([$name]);
        $row = $ex->fetch();
        if ($row) {
            $cid = (int)$row['id'];
            $pdo->prepare('UPDATE companies SET is_active = 1 WHERE id = ?')->execute([$cid]);
        } else {
            $pdo->prepare('INSERT INTO companies (name, code, is_active, created_at) VALUES (?, ?, 1, ?)')->execute([$name, $code, utc_now()]);
            $cid = (int)$pdo->lastInsertId();
        }
        $c = $pdo->prepare('SELECT * FROM companies WHERE id = ?');
        $c->execute([$cid]);
        json_out(['company' => $c->fetch()], 201);
    }

    if ($method === 'DELETE' && preg_match('#^/admin/companies/(\d+)$#', $route, $m)) {
        require_user($pdo, $secret, true, true);
        $pdo->prepare('UPDATE companies SET is_active = 0 WHERE id = ?')->execute([(int)$m[1]]);
        json_out(['ok' => true]);
    }

    if ($method === 'POST' && $route === '/admin/projects') {
        require_user($pdo, $secret, true, true);
        $b = get_json_body();
        $name = trim((string)($b['name'] ?? ''));
        $cid = !empty($b['company_id']) ? (int)$b['company_id'] : null;
        $pdo->prepare('INSERT INTO projects (company_id, name, code, is_active, created_at) VALUES (?, ?, NULL, 1, ?)')->execute([$cid, $name, utc_now()]);
        $pid = (int)$pdo->lastInsertId();
        $p = $pdo->prepare('SELECT * FROM projects WHERE id = ?');
        $p->execute([$pid]);
        json_out(['project' => $p->fetch()], 201);
    }

    if ($method === 'DELETE' && preg_match('#^/admin/projects/(\d+)$#', $route, $m)) {
        require_user($pdo, $secret, true, true);
        $pdo->prepare('UPDATE projects SET is_active = 0 WHERE id = ?')->execute([(int)$m[1]]);
        json_out(['ok' => true]);
    }

    if ($method === 'POST' && $route === '/admin/expense-types') {
        require_user($pdo, $secret, true, true);
        $b = get_json_body();
        $name = trim((string)($b['name'] ?? ''));
        $kind = $b['kind'] ?? 'expense';
        $ex = $pdo->prepare('SELECT id FROM expense_types WHERE LOWER(name) = LOWER(?)');
        $ex->execute([$name]);
        $row = $ex->fetch();
        if ($row) {
            $eid = (int)$row['id'];
            $pdo->prepare('UPDATE expense_types SET is_active = 1, kind = ? WHERE id = ?')->execute([$kind, $eid]);
        } else {
            $pdo->prepare('INSERT INTO expense_types (name, kind, is_active) VALUES (?, ?, 1)')->execute([$name, $kind]);
            $eid = (int)$pdo->lastInsertId();
        }
        $e = $pdo->prepare('SELECT * FROM expense_types WHERE id = ?');
        $e->execute([$eid]);
        json_out(['expense_type' => $e->fetch()], 201);
    }

    if ($method === 'DELETE' && preg_match('#^/admin/expense-types/(\d+)$#', $route, $m)) {
        require_user($pdo, $secret, true, true);
        $pdo->prepare('UPDATE expense_types SET is_active = 0 WHERE id = ?')->execute([(int)$m[1]]);
        json_out(['ok' => true]);
    }

    if ($method === 'GET' && $route === '/admin/settings') {
        require_user($pdo, $secret, true, true);
        $s = [];
        foreach ($pdo->query('SELECT key, value FROM app_settings')->fetchAll() as $r) $s[$r['key']] = $r['value'] ?? '';
        if (!empty($s['apps_script_secret'])) $s['apps_script_secret'] = '••••••••';
        if (!empty($s['service_account_json'])) $s['service_account_json'] = 'Configured (hidden)';
        json_out(['settings' => $s]);
    }

    if ($method === 'PUT' && $route === '/admin/settings') {
        $admin = require_user($pdo, $secret, true, true);
        $b = get_json_body();
        $st = $pdo->prepare('INSERT OR REPLACE INTO app_settings (key, value) VALUES (?, ?)');
        foreach ($b as $k => $v) {
            if ($v === null) continue;
            if ($k === 'apps_script_secret' && $v === '••••••••') continue;
            if ($k === 'service_account_json' && $v === 'Configured (hidden)') continue;
            $st->execute([$k, trim((string)$v)]);
        }
        log_audit($pdo, $admin['id'], $admin['email'], 'settings_updated', implode(', ', array_keys($b)));
        json_out(['ok' => true]);
    }

    if ($method === 'GET' && $route === '/admin/apps-script') {
        require_user($pdo, $secret, true, true);
        $gs_path = $BASE_DIR . '/google_apps_script/Code.gs';
        $code = file_exists($gs_path) ? (string)file_get_contents($gs_path) : '';
        json_out(['code' => $code]);
    }

    if ($method === 'GET' && $route === '/admin/audit-logs') {
        require_user($pdo, $secret, true, true);
        $limit = min(max((int)($_GET['limit'] ?? 100), 1), 300);
        $st = $pdo->prepare('SELECT * FROM audit_logs ORDER BY id DESC LIMIT ?');
        $st->execute([$limit]);
        json_out(['logs' => $st->fetchAll()]);
    }

    if ($method === 'GET' && $route === '/admin/backup-json') {
        $admin = require_user($pdo, $secret, true, true);
        $snap = export_backup_snapshot_php($pdo);
        log_audit($pdo, $admin['id'], $admin['email'], 'backup_exported', 'json_snapshot');
        send_cors_headers();
        header('Content-Type: application/json; charset=utf-8');
        header('Content-Disposition: attachment; filename="AccountsFlow_Full_Backup.json"');
        echo json_encode($snap, JSON_PRETTY_PRINT | JSON_UNESCAPED_UNICODE);
        exit;
    }

    if ($method === 'POST' && $route === '/admin/restore-json') {
        $admin = require_user($pdo, $secret, true, true);
        $b = get_json_body();
        $res = restore_backup_snapshot_php($pdo, $b);
        log_audit($pdo, $admin['id'], $admin['email'], 'backup_restored', json_encode($res['restored']));
        json_out($res);
    }

    // Accounts
    if ($method === 'GET' && $route === '/accounts') {
        $user = require_user($pdo, $secret, true, false);
        $clauses = ['t.bank_account_id = b.id'];
        $params = [];
        if (!empty($_GET['date_from'])) { $clauses[] = 't.txn_date >= ?'; $params[] = $_GET['date_from']; }
        if (!empty($_GET['date_to'])) { $clauses[] = 't.txn_date <= ?'; $params[] = $_GET['date_to']; }
        $join = implode(' AND ', $clauses);
        $st = $pdo->prepare("
            SELECT b.*, c.name AS default_company_name,
                   (SELECT COUNT(*) FROM statements s WHERE s.bank_account_id = b.id) AS statement_count,
                   COUNT(t.id) AS txn_count,
                   SUM(CASE WHEN t.tag_status = 'untagged' THEN 1 ELSE 0 END) AS untagged_count,
                   COALESCE(SUM(CASE WHEN t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS total_debit,
                   COALESCE(SUM(CASE WHEN t.direction = 'CREDIT' THEN t.amount ELSE 0 END), 0) AS total_credit,
                   COALESCE(SUM(CASE WHEN t.classification IN ('company_expense', 'business') AND t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS company_spend,
                   COALESCE(SUM(CASE WHEN t.classification = 'brother_advance' AND t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS brother_spend,
                   COALESCE(SUM(CASE WHEN t.classification = 'personal' AND t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS personal_spend,
                   COALESCE(SUM(CASE WHEN t.classification = 'transfer' AND t.direction = 'DEBIT' THEN t.amount ELSE 0 END), 0) AS cc_bills_or_transfers_paid
            FROM bank_accounts b
            LEFT JOIN companies c ON c.id = b.default_company_id
            LEFT JOIN transactions t ON $join
            GROUP BY b.id ORDER BY b.id ASC
        ");
        $st->execute($params);
        $accounts = array_values(array_filter($st->fetchAll(), function ($a) use ($user) {
            return can_access_account($user, (int)$a['id']);
        }));
        json_out(['accounts' => $accounts]);
    }

    if ($method === 'POST' && $route === '/accounts') {
        $user = require_user($pdo, $secret, true, false);
        $b = get_json_body();
        $name = trim((string)($b['account_name'] ?? ''));
        $bank = trim((string)($b['bank_name'] ?? ''));
        $last4 = substr(preg_replace('/\D/', '', (string)($b['account_number_last4'] ?? '')), -4) ?: null;
        $kind = $b['account_kind'] ?? 'bank_account';
        $scope = $b['account_scope'] ?? 'mixed';
        $def_co = !empty($b['default_company_id']) ? (int)$b['default_company_id'] : null;
        $now = utc_now();
        $pdo->prepare('INSERT INTO bank_accounts (account_name, bank_name, account_number_last4, account_kind, account_scope, default_company_id, currency, created_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)')
            ->execute([$name, $bank, $last4, $kind, $scope, $def_co, 'INR', $user['id'], $now]);
        $aid = (int)$pdo->lastInsertId();
        $a = $pdo->prepare('SELECT * FROM bank_accounts WHERE id = ?');
        $a->execute([$aid]);
        json_out(['account' => $a->fetch()], 201);
    }

    if ($method === 'GET' && preg_match('#^/accounts/(\d+)/detail$#', $route, $m)) {
        $user = require_user($pdo, $secret, true, false);
        $aid = (int)$m[1];
        if (!can_access_account($user, $aid)) json_err('Access denied.', 403);
        $aStmt = $pdo->prepare('SELECT b.*, c.name AS default_company_name FROM bank_accounts b LEFT JOIN companies c ON c.id = b.default_company_id WHERE b.id = ?');
        $aStmt->execute([$aid]);
        $account = $aStmt->fetch();
        if (!$account) json_err('Account not found.', 404);

        $filters = ['bank_account_id' => $aid, 'date_from' => $_GET['date_from'] ?? '', 'date_to' => $_GET['date_to'] ?? ''];
        $summary = build_summary_data($pdo, $filters, null);

        $sStmt = $pdo->prepare("
            SELECT s.*, u.name AS uploaded_by_name, COUNT(t.id) AS txn_count,
                   SUM(CASE WHEN t.tag_status = 'untagged' THEN 1 ELSE 0 END) AS untagged_count
            FROM statements s LEFT JOIN users u ON u.id = s.uploaded_by
            LEFT JOIN transactions t ON t.statement_id = s.id
            WHERE s.bank_account_id = ? GROUP BY s.id ORDER BY s.uploaded_at DESC, s.id DESC
        ");
        $sStmt->execute([$aid]);
        $statements = $sStmt->fetchAll();

        $tc = ['t.bank_account_id = ?'];
        $tp = [$aid];
        if (!empty($_GET['date_from'])) { $tc[] = 't.txn_date >= ?'; $tp[] = $_GET['date_from']; }
        if (!empty($_GET['date_to'])) { $tc[] = 't.txn_date <= ?'; $tp[] = $_GET['date_to']; }
        $tStmt = $pdo->prepare('SELECT t.*, b.account_name, b.bank_name, b.account_kind, b.account_scope, s.filename AS statement_filename FROM transactions t JOIN bank_accounts b ON b.id = t.bank_account_id JOIN statements s ON s.id = t.statement_id WHERE ' . implode(' AND ', $tc) . ' ORDER BY t.txn_date DESC, t.id DESC LIMIT 300');
        $tStmt->execute($tp);
        $txns = $tStmt->fetchAll();

        $cc_c = ["t.direction = 'DEBIT'", "t.classification = 'transfer'"];
        $cc_p = [];
        if ($account['account_kind'] !== 'credit_card') { $cc_c[] = 't.bank_account_id = ?'; $cc_p[] = $aid; }
        else { $cc_c[] = "b.account_kind IN ('bank_account', 'cred')"; }
        if (!empty($_GET['date_from'])) { $cc_c[] = 't.txn_date >= ?'; $cc_p[] = $_GET['date_from']; }
        if (!empty($_GET['date_to'])) { $cc_c[] = 't.txn_date <= ?'; $cc_p[] = $_GET['date_to']; }
        $ccStmt = $pdo->prepare('SELECT t.id, t.txn_date, t.amount, t.raw_narration, t.description, t.payment_mode, b.account_name, b.bank_name FROM transactions t JOIN bank_accounts b ON b.id = t.bank_account_id WHERE ' . implode(' AND ', $cc_c) . ' ORDER BY t.txn_date DESC LIMIT 50');
        $ccStmt->execute($cc_p);
        json_out(['account' => $account, 'summary' => $summary, 'statements' => $statements, 'transactions' => $txns, 'related_cc_payments' => $ccStmt->fetchAll()]);
    }

    if ($method === 'DELETE' && preg_match('#^/accounts/(\d+)$#', $route, $m)) {
        $user = require_user($pdo, $secret, true, false);
        $aid = (int)$m[1];
        $st = $pdo->prepare('SELECT * FROM bank_accounts WHERE id = ?');
        $st->execute([$aid]);
        $ex = $st->fetch();
        if (!$ex) json_err('Account not found.', 404);
        if ($user['role'] !== 'admin' && (int)$ex['created_by'] !== $user['id']) json_err('Permission denied.', 403);
        $pdo->prepare('DELETE FROM bank_accounts WHERE id = ?')->execute([$aid]);
        log_audit($pdo, $user['id'], $user['email'], 'account_deleted', $ex['account_name']);
        json_out(['ok' => true]);
    }

    if ($method === 'POST' && preg_match('#^/accounts/(\d+)/recalculate-currency$#', $route, $m)) {
        $user = require_user($pdo, $secret, true, false);
        $aid = (int)$m[1];
        if (!can_access_account($user, $aid)) json_err('Access denied.', 403);
        $b = get_json_body();
        $cur = strtoupper(trim((string)($b['currency_code'] ?? 'VND')));
        $rate = (float)($b['exchange_rate'] ?? 0);
        if ($rate <= 0) json_err('Invalid exchange rate.');
        $rows = $pdo->prepare('SELECT id, amount, original_currency, original_amount FROM transactions WHERE bank_account_id = ?');
        $rows->execute([$aid]);
        $upd = $pdo->prepare('UPDATE transactions SET amount = ?, original_currency = ?, original_amount = ?, exchange_rate = ?, synced_to_sheet = 0 WHERE id = ?');
        $cnt = 0;
        foreach ($rows->fetchAll() as $r) {
            $orig = ($r['original_currency'] === $cur && $r['original_amount']) ? (float)$r['original_amount'] : (float)$r['amount'];
            $upd->execute([round($orig * $rate, 2), $cur, round($orig, 2), $rate, $r['id']]);
            $cnt++;
        }
        json_out(['ok' => true, 'updated_count' => $cnt]);
    }

    // Statements
    if ($method === 'GET' && $route === '/statements') {
        $user = require_user($pdo, $secret, true, false);
        $rows = $pdo->query("
            SELECT s.*, b.account_name, b.bank_name, b.account_kind, b.account_scope, u.name AS uploaded_by_name,
                   COUNT(t.id) AS txn_count,
                   SUM(CASE WHEN t.tag_status = 'tagged' THEN 1 ELSE 0 END) AS tagged_count,
                   SUM(CASE WHEN t.tag_status = 'untagged' THEN 1 ELSE 0 END) AS untagged_count,
                   SUM(CASE WHEN t.tag_status = 'skipped' THEN 1 ELSE 0 END) AS skipped_count
            FROM statements s JOIN bank_accounts b ON b.id = s.bank_account_id
            LEFT JOIN users u ON u.id = s.uploaded_by
            LEFT JOIN transactions t ON t.statement_id = s.id
            GROUP BY s.id ORDER BY s.uploaded_at DESC, s.id DESC
        ")->fetchAll();
        $out = array_values(array_filter($rows, function ($s) use ($user) {
            return can_access_account($user, (int)$s['bank_account_id']);
        }));
        json_out(['statements' => $out]);
    }

    if ($method === 'PATCH' && preg_match('#^/statements/(\d+)/account$#', $route, $m)) {
        $user = require_user($pdo, $secret, true, false);
        $sid = (int)$m[1];
        $b = get_json_body();
        $new_aid = (int)($b['bank_account_id'] ?? 0);
        if (!can_access_account($user, $new_aid)) json_err('Access denied.', 403);
        $t = $pdo->prepare('SELECT * FROM bank_accounts WHERE id = ?');
        $t->execute([$new_aid]);
        $acc = $t->fetch();
        if (!$acc) json_err('Target account not found.', 404);
        $pdo->prepare('UPDATE statements SET bank_account_id = ? WHERE id = ?')->execute([$new_aid, $sid]);
        $pdo->prepare('UPDATE transactions SET bank_account_id = ?, source_kind = ?, synced_to_sheet = 0 WHERE statement_id = ?')->execute([$new_aid, $acc['account_kind'], $sid]);
        json_out(['ok' => true, 'account_name' => $acc['account_name']]);
    }

    if ($method === 'DELETE' && preg_match('#^/statements/(\d+)$#', $route, $m)) {
        $user = require_user($pdo, $secret, true, false);
        $sid = (int)$m[1];
        $st = $pdo->prepare('SELECT * FROM statements WHERE id = ?');
        $st->execute([$sid]);
        $row = $st->fetch();
        if (!$row) json_err('Statement not found.', 404);
        if ($user['role'] !== 'admin' && (int)$row['uploaded_by'] !== $user['id']) json_err('Permission denied.', 403);
        $pdo->prepare('DELETE FROM statements WHERE id = ?')->execute([$sid]);
        json_out(['ok' => true]);
    }

    // Client-parsed Batch Upload (used by Hostinger frontend)
    if ($method === 'POST' && $route === '/statements/import-parsed-batch') {
        $user = require_user($pdo, $secret, true, false);
        $b = get_json_body();
        $account_mode = (string)($b['account_mode'] ?? 'auto');
        $auto_create = (bool)($b['auto_create_missing'] ?? true);
        $files = $b['files'] ?? [];
        if (!is_array($files) || empty($files)) json_err('No statement files provided.');

        $results = [];
        $total_imp = 0; $total_dup = 0; $total_cross = 0;
        $now = utc_now();

        foreach ($files as $f) {
            $fname = basename((string)($f['filename'] ?? 'statement.csv'));
            $ftype = (string)($f['file_type'] ?? 'csv');
            $fhash = (string)($f['file_hash'] ?? '');
            $txns = $f['transactions'] ?? [];
            $signals = $f['signals'] ?? [];
            $b64 = (string)($f['base64_content'] ?? '');

            if (empty($txns)) {
                $results[] = ['filename' => $fname, 'status' => 'error', 'error' => 'No transactions parsed in file'];
                continue;
            }

            // Resolve or create target account
            $account = null;
            $auto_created = false;
            $match_reason = 'Manually selected source';

            if (strtolower($account_mode) === 'auto') {
                $all_accs = array_values(array_filter($pdo->query('SELECT * FROM bank_accounts ORDER BY id ASC')->fetchAll(), function ($a) use ($user) {
                    return can_access_account($user, (int)$a['id']);
                }));
                $best_score = -999; $best_reasons = [];
                $meta_lower = strtolower((string)($signals['combined_meta'] ?? $fname));
                $prov_lower = strtolower((string)($signals['detected_provider'] ?? ''));
                $l4_list = $signals['last4_candidates'] ?? [];
                $p_last4 = $signals['primary_last4'] ?? null;
                $det_kind = $signals['detected_kind'] ?? 'bank_account';

                foreach ($all_accs as $acc) {
                    $sc = 0; $rs = [];
                    $al4 = trim((string)($acc['account_number_last4'] ?? ''));
                    if ($al4 !== '' && in_array($al4, $l4_list, true)) { $sc += 100; $rs[] = "Matched ••••$al4"; }
                    elseif ($al4 !== '' && $p_last4 && $al4 !== $p_last4) { $sc -= 60; }
                    if ($acc['account_kind'] === $det_kind) { $sc += 40; $rs[] = "Matched type ($det_kind)"; }
                    else { $sc -= 30; }
                    $ab = strtolower(trim((string)$acc['bank_name']));
                    if ($ab !== '' && (strpos($meta_lower, $ab) !== false || ($prov_lower !== '' && $ab === $prov_lower))) {
                        $sc += 35; $rs[] = "Matched provider ({$acc['bank_name']})";
                    }
                    if ($sc > $best_score) { $best_score = $sc; $account = $acc; $best_reasons = $rs; }
                }
                $thresh = in_array($det_kind, ['paytm', 'cred'], true) ? 40 : 50;
                if ($account && $best_score >= $thresh) {
                    $match_reason = implode('; ', $best_reasons) ?: ($signals['kind_reason'] ?? 'Matched');
                } elseif ($auto_create) {
                    $sugg_name = (string)($signals['suggested_name'] ?? $fname);
                    $sugg_prov = (string)($signals['detected_provider'] ?? 'Bank');
                    $pdo->prepare('INSERT INTO bank_accounts (account_name, bank_name, account_number_last4, account_kind, account_scope, default_company_id, currency, created_by, created_at) VALUES (?, ?, ?, ?, ?, NULL, ?, ?, ?)')
                        ->execute([$sugg_name, $sugg_prov, $p_last4, $det_kind, 'mixed', 'INR', $user['id'], $now]);
                    $aid = (int)$pdo->lastInsertId();
                    $aSt = $pdo->prepare('SELECT * FROM bank_accounts WHERE id = ?');
                    $aSt->execute([$aid]);
                    $account = $aSt->fetch();
                    $auto_created = true;
                    $match_reason = 'Auto-created (' . ($signals['kind_reason'] ?? $det_kind) . ')';
                } else {
                    $results[] = ['filename' => $fname, 'status' => 'error', 'error' => 'Could not match an existing source'];
                    continue;
                }
            } else {
                $aid = (int)$account_mode;
                if (!can_access_account($user, $aid)) { $results[] = ['filename' => $fname, 'status' => 'error', 'error' => 'Access denied']; continue; }
                $aSt = $pdo->prepare('SELECT * FROM bank_accounts WHERE id = ?');
                $aSt->execute([$aid]);
                $account = $aSt->fetch();
                if (!$account) { $results[] = ['filename' => $fname, 'status' => 'error', 'error' => 'Account not found']; continue; }
            }

            $aid = (int)$account['id'];
            if ($fhash !== '') {
                $dSt = $pdo->prepare('SELECT filename, uploaded_at FROM statements WHERE bank_account_id = ? AND file_hash = ?');
                $dSt->execute([$aid, $fhash]);
                $dup = $dSt->fetch();
                if ($dup) {
                    $results[] = [
                        'filename' => $fname, 'status' => 'duplicate_file', 'account_id' => $aid,
                        'account_name' => $account['account_name'], 'account_kind' => $account['account_kind'],
                        'error' => "Duplicate statement blocked: '{$dup['filename']}' already uploaded on " . substr($dup['uploaded_at'], 0, 10),
                    ];
                    continue;
                }
            }

            $safe_name = preg_replace('/[^a-zA-Z0-9._-]/', '_', $fname);
            $stored_path = $STATEMENTS_DIR . "/{$aid}_" . str_replace(':', '-', $now) . "_$safe_name";
            if ($b64 !== '') {
                @file_put_contents($stored_path, base64_decode($b64));
            }

            $dates = array_values(array_filter(array_map(function ($t) { return $t['txn_date'] ?? null; }, $txns)));
            sort($dates);
            $p_start = $dates[0] ?? null;
            $p_end = !empty($dates) ? $dates[count($dates) - 1] : null;
            $skind = $account['account_kind'] ?: 'bank_account';

            $pdo->prepare('INSERT INTO statements (bank_account_id, filename, stored_path, file_type, file_hash, period_start, period_end, total_rows, imported_rows, duplicate_rows, cross_duplicate_rows, uploaded_by, uploaded_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, 0, 0, ?, ?)')
                ->execute([$aid, $fname, $stored_path, $ftype, $fhash, $p_start, $p_end, count($txns), $user['id'], $now]);
            $sid = (int)$pdo->lastInsertId();

            $base_cls = ($account['account_scope'] === 'personal') ? 'personal' : 'company_expense';
            $imp = 0; $dups = 0; $cdups = 0; $occ = [];

            foreach ($txns as $t) {
                $nar = (string)($t['raw_narration'] ?? 'Transaction');
                $dir = (string)($t['direction'] ?? 'DEBIT');
                $amt = round((float)($t['amount'] ?? 0), 2);
                $dt = (string)($t['txn_date'] ?? date('Y-m-d'));
                if ($amt <= 0) continue;
                $ref = trim((string)($t['reference_no'] ?? ''));
                $sig_key = implode('|', [$aid, $dt, $dir, number_format($amt, 2, '.', ''), substr($ref ?: strtolower($nar), 0, 120)]);
                $occ[$sig_key] = ($occ[$sig_key] ?? 0) + 1;
                $dedup = hash('sha256', $sig_key . '#' . $occ[$sig_key]);

                $ex = $pdo->prepare('SELECT id FROM transactions WHERE dedup_hash = ?');
                $ex->execute([$dedup]);
                if ($ex->fetch()) { $dups++; continue; }

                if (strlen($ref) >= 8) {
                    $cm = $pdo->prepare('SELECT id, source_kind, merged_sources, extracted_payee, extra_metadata_json FROM transactions WHERE reference_no = ? AND direction = ? AND ABS(amount - ?) < 0.01 AND bank_account_id != ? AND ABS(JULIANDAY(txn_date) - JULIANDAY(?)) <= 2 LIMIT 1');
                    $cm->execute([$ref, $dir, $amt, $aid, $dt]);
                    $hit = $cm->fetch();
                    if ($hit) {
                        $cdups++;
                        $srcs = array_values(array_filter(array_map('trim', explode(',', (string)($hit['merged_sources'] ?: $hit['source_kind'])))));
                        if (!in_array($skind, $srcs, true)) $srcs[] = $skind;
                        $better_payee = in_array($skind, ['paytm', 'cred'], true) && !empty($t['extracted_payee']) ? $t['extracted_payee'] : ($hit['extracted_payee'] ?: ($t['extracted_payee'] ?? null));
                        $pdo->prepare('UPDATE transactions SET merged_sources = ?, extracted_payee = ? WHERE id = ?')
                            ->execute([implode(', ', $srcs), $better_payee, $hit['id']]);
                        continue;
                    }
                }

                $sugg_mode = $t['suggested_payment_mode'] ?? 'Other';
                if ($skind === 'credit_card' && !in_array($sugg_mode, ['UPI', 'Card'], true)) $sugg_mode = 'Card';
                elseif ($skind === 'paytm' && $sugg_mode === 'Other') $sugg_mode = 'UPI';
                $init_cls = !empty($t['is_cc_bill_payment']) ? 'transfer' : $base_cls;

                $emi_info = detect_emi_details_php($nar, $skind);
                $emi_comp = $t['emi_component'] ?? $emi_info['emi_component'];
                $emi_plan = $t['emi_plan'] ?? $emi_info['emi_plan'];

                $init_status = 'untagged';
                $init_exp_type = null; $init_desc = null; $init_cid = null; $init_cname = null; $init_tby = null; $init_tat = null;
                if ($emi_comp && $init_cls !== 'transfer') {
                    $init_status = 'tagged';
                    $init_exp_type = $t['auto_expense_type'] ?? $emi_info['auto_expense_type'];
                    $init_desc = $t['auto_description'] ?? $emi_info['auto_description'];
                    $init_tby = $user['id'];
                    $init_tat = $now;
                    if ($init_cls === 'personal') {
                        $init_cname = 'Personal';
                    } else {
                        $init_cid = !empty($account['default_company_id']) ? (int)$account['default_company_id'] : null;
                        if (!$init_cid) {
                            $co = $pdo->query('SELECT id, name FROM companies WHERE is_active = 1 ORDER BY id ASC LIMIT 1')->fetch();
                            if ($co) { $init_cid = (int)$co['id']; $init_cname = $co['name']; }
                        } else {
                            $cs = $pdo->prepare('SELECT name FROM companies WHERE id = ?');
                            $cs->execute([$init_cid]);
                            $init_cname = ($cs->fetch()['name'] ?? null);
                        }
                    }
                }

                $pdo->prepare('INSERT INTO transactions (statement_id, bank_account_id, source_kind, merged_sources, txn_date, value_date, raw_narration, direction, amount, original_currency, original_amount, exchange_rate, closing_balance, reference_no, upi_id, extracted_payee, detected_mode, extra_metadata_json, dedup_hash, tag_status, classification, company_id, company_name, expense_type, description, payment_mode, emi_component, emi_plan, tagged_by, tagged_at, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)')
                    ->execute([
                        $sid, $aid, $skind, $skind, $dt, $t['value_date'] ?? null, $nar, $dir, $amt,
                        $t['original_currency'] ?? 'INR', $t['original_amount'] ?? $amt, $t['exchange_rate'] ?? 1.0,
                        $t['closing_balance'] ?? null, $ref ?: null, $t['upi_id'] ?? null, $t['extracted_payee'] ?? null,
                        $t['detected_mode'] ?? null, $t['extra_metadata_json'] ?? '{}', $dedup,
                        $init_status, $init_cls, $init_cid, $init_cname, $init_exp_type, $init_desc,
                        $sugg_mode, $emi_comp, $emi_plan, $init_tby, $init_tat, $now,
                    ]);
                $imp++;
            }

            $pdo->prepare('UPDATE statements SET imported_rows = ?, duplicate_rows = ?, cross_duplicate_rows = ? WHERE id = ?')
                ->execute([$imp, $dups, $cdups, $sid]);
            log_audit($pdo, $user['id'], $user['email'], 'statement_uploaded', "file=$fname, source=$skind, imported=$imp");
            $total_imp += $imp; $total_dup += $dups; $total_cross += $cdups;
            $results[] = [
                'filename' => $fname, 'status' => 'imported', 'statement_id' => $sid, 'account_id' => $aid,
                'account_name' => $account['account_name'], 'account_kind' => $skind,
                'auto_created' => $auto_created, 'match_reason' => $match_reason,
                'imported_count' => $imp, 'duplicate_count' => $dups, 'cross_duplicate_count' => $cdups,
            ];
        }

        json_out([
            'results' => $results, 'total_files' => count($files),
            'total_imported' => $total_imp, 'total_duplicates' => $total_dup, 'total_cross_duplicates' => $total_cross,
        ], 201);
    }

    // Transactions
    if ($method === 'GET' && $route === '/transactions') {
        $user = require_user($pdo, $secret, true, false);
        $clauses = ['1=1']; $params = [];
        if ($user['role'] !== 'admin' && $user['allowed_accounts'] !== null) {
            if (empty($user['allowed_accounts'])) json_out(['transactions' => [], 'total' => 0]);
            $ph = implode(',', array_fill(0, count($user['allowed_accounts']), '?'));
            $clauses[] = "t.bank_account_id IN ($ph)";
            $params = array_merge($params, $user['allowed_accounts']);
        }
        if (!empty($_GET['statement_id'])) { $clauses[] = 't.statement_id = ?'; $params[] = (int)$_GET['statement_id']; }
        if (!empty($_GET['bank_account_id'])) { $clauses[] = 't.bank_account_id = ?'; $params[] = (int)$_GET['bank_account_id']; }
        if (!empty($_GET['account_kind'])) { $clauses[] = 'b.account_kind = ?'; $params[] = $_GET['account_kind']; }
        if (!empty($_GET['tag_status'])) { $clauses[] = 't.tag_status = ?'; $params[] = $_GET['tag_status']; }
        if (!empty($_GET['classification'])) {
            if ($_GET['classification'] === 'business') $clauses[] = "t.classification IN ('company_expense', 'brother_advance', 'business')";
            else { $clauses[] = 't.classification = ?'; $params[] = $_GET['classification']; }
        }
        if (!empty($_GET['payment_mode'])) { $clauses[] = 't.payment_mode = ?'; $params[] = $_GET['payment_mode']; }
        if (isset($_GET['bill_available']) && $_GET['bill_available'] !== '') { $clauses[] = 't.bill_available = ?'; $params[] = (int)$_GET['bill_available']; }
        if (!empty($_GET['search'])) {
            $like = '%' . trim((string)$_GET['search']) . '%';
            $clauses[] = '(t.raw_narration LIKE ? OR t.extracted_payee LIKE ? OR t.description LIKE ? OR t.reference_no LIKE ? OR t.upi_id LIKE ? OR t.company_name LIKE ? OR t.project_name LIKE ?)';
            for ($i = 0; $i < 7; $i++) $params[] = $like;
        }
        $where = implode(' AND ', $clauses);
        $cntSt = $pdo->prepare("SELECT COUNT(*) FROM transactions t JOIN bank_accounts b ON b.id = t.bank_account_id WHERE $where");
        $cntSt->execute($params);
        $total = (int)$cntSt->fetchColumn();
        $limit = min(max((int)($_GET['limit'] ?? 200), 1), 2000);
        $offset = max((int)($_GET['offset'] ?? 0), 0);
        $rSt = $pdo->prepare("SELECT t.*, b.account_name, b.bank_name, b.account_kind, b.account_scope, b.default_company_id, s.filename AS statement_filename, u.name AS tagged_by_name FROM transactions t JOIN bank_accounts b ON b.id = t.bank_account_id JOIN statements s ON s.id = t.statement_id LEFT JOIN users u ON u.id = t.tagged_by WHERE $where ORDER BY t.txn_date DESC, t.id DESC LIMIT ? OFFSET ?");
        $rSt->execute(array_merge($params, [$limit, $offset]));
        $rows = $rSt->fetchAll();
        foreach ($rows as &$r) $r['extra_metadata'] = $r['extra_metadata_json'] ? (json_decode($r['extra_metadata_json'], true) ?: []) : [];
        json_out(['transactions' => $rows, 'total' => $total]);
    }

    if ($method === 'GET' && $route === '/transactions/queue') {
        $user = require_user($pdo, $secret, true, false);
        $clauses = ["t.tag_status IN ('untagged', 'skipped')"]; $params = [];
        if (!empty($_GET['statement_id'])) { $clauses[] = 't.statement_id = ?'; $params[] = (int)$_GET['statement_id']; }
        if (!empty($_GET['bank_account_id'])) { $clauses[] = 't.bank_account_id = ?'; $params[] = (int)$_GET['bank_account_id']; }
        $where = implode(' AND ', $clauses);
        $st = $pdo->prepare("SELECT t.*, b.account_name, b.bank_name, b.account_kind, b.account_scope, b.default_company_id, s.filename AS statement_filename FROM transactions t JOIN bank_accounts b ON b.id = t.bank_account_id JOIN statements s ON s.id = t.statement_id WHERE $where ORDER BY CASE t.tag_status WHEN 'untagged' THEN 0 ELSE 1 END, t.txn_date ASC, t.id ASC");
        $st->execute($params);
        $rows = $st->fetchAll();
        $rules = $pdo->query('SELECT r.*, c.name AS company_name, p.name AS project_name FROM tagging_rules r LEFT JOIN companies c ON c.id = r.company_id LEFT JOIN projects p ON p.id = r.project_id ORDER BY r.id DESC')->fetchAll();
        foreach ($rows as &$r) {
            $r['extra_metadata'] = $r['extra_metadata_json'] ? (json_decode($r['extra_metadata_json'], true) ?: []) : [];
            $hay = strtolower(implode(' ', array_filter([$r['extracted_payee'], $r['raw_narration'], $r['upi_id']])));
            $r['suggested_rule'] = null;
            foreach ($rules as $rule) {
                $pat = strtolower(trim((string)($rule['match_pattern'] ?? '')));
                if ($pat !== '' && strpos($hay, $pat) !== false) { $r['suggested_rule'] = $rule; break; }
            }
        }
        json_out(['queue' => $rows]);
    }

    if ($method === 'GET' && $route === '/transactions/rules') {
        require_user($pdo, $secret, true, false);
        $rules = $pdo->query('SELECT r.*, c.name AS company_name, p.name AS project_name FROM tagging_rules r LEFT JOIN companies c ON c.id = r.company_id LEFT JOIN projects p ON p.id = r.project_id ORDER BY r.id DESC')->fetchAll();
        json_out(['rules' => $rules]);
    }

    if ($method === 'DELETE' && preg_match('#^/transactions/rules/(\d+)$#', $route, $m)) {
        require_user($pdo, $secret, true, false);
        $pdo->prepare('DELETE FROM tagging_rules WHERE id = ?')->execute([(int)$m[1]]);
        json_out(['ok' => true]);
    }

    if ($method === 'POST' && $route === '/transactions/auto-detect-emi') {
        $user = require_user($pdo, $secret, true, false);
        $b = get_json_body();
        $target_aid = !empty($b['bank_account_id']) ? (int)$b['bank_account_id'] : null;
        $auto_tag = !array_key_exists('auto_tag_untagged', $b) || !empty($b['auto_tag_untagged']);
        if ($target_aid !== null && !can_access_account($user, $target_aid)) json_err('Access denied.', 403);

        $clauses = ['1=1']; $params = [];
        if ($target_aid !== null) { $clauses[] = 't.bank_account_id = ?'; $params[] = $target_aid; }
        $st = $pdo->prepare('SELECT t.*, b.account_kind, b.account_scope, b.default_company_id FROM transactions t JOIN bank_accounts b ON b.id = t.bank_account_id WHERE ' . implode(' AND ', $clauses));
        $st->execute($params);
        $rows = $st->fetchAll();

        $first_co = $pdo->query('SELECT id, name FROM companies WHERE is_active = 1 ORDER BY id ASC LIMIT 1')->fetch();
        $now = utc_now();
        $scanned = 0; $detected = 0; $tagged = 0;

        $upTagSt = $pdo->prepare("UPDATE transactions SET emi_component=?, emi_plan=?, tag_status='tagged', classification=?, company_id=?, company_name=?, expense_type=COALESCE(NULLIF(expense_type,''), ?), description=COALESCE(NULLIF(description,''), ?), payment_mode=?, tagged_by=COALESCE(tagged_by, ?), tagged_at=COALESCE(tagged_at, ?), synced_to_sheet=0 WHERE id=?");
        $upEmiOnly = $pdo->prepare('UPDATE transactions SET emi_component=?, emi_plan=? WHERE id=?');

        foreach ($rows as $row) {
            if (!can_access_account($user, (int)$row['bank_account_id'])) continue;
            $scanned++;
            $info = detect_emi_details_php((string)($row['raw_narration'] ?? ''), (string)($row['account_kind'] ?? 'bank_account'));
            $comp = $info['emi_component'];
            if (!$comp) continue;
            $detected++;
            $plan = $info['emi_plan'];

            if ($auto_tag && ($row['tag_status'] ?? '') !== 'tagged' && ($row['classification'] ?? '') !== 'transfer') {
                $cls = ($row['account_scope'] ?? '') === 'personal' ? 'personal' : ($row['classification'] ?: 'company_expense');
                $cid = $row['company_id'] ? (int)$row['company_id'] : null;
                $cname = $row['company_name'] ?: null;
                if ($cls === 'personal') { $cid = null; $cname = 'Personal'; }
                elseif (!$cid) {
                    $cid = !empty($row['default_company_id']) ? (int)$row['default_company_id'] : ($first_co ? (int)$first_co['id'] : null);
                    if ($cid) {
                        $cs = $pdo->prepare('SELECT name FROM companies WHERE id = ?');
                        $cs->execute([$cid]);
                        $cname = ($cs->fetch()['name'] ?? null);
                    }
                }
                $new_mode = ($row['account_kind'] === 'credit_card') ? 'Card' : ($row['payment_mode'] ?: 'Card');
                $upTagSt->execute([$comp, $plan, $cls, $cid, $cname, $info['auto_expense_type'], $info['auto_description'], $new_mode, $user['id'], $now, $row['id']]);
                $tagged++;
            } else {
                $upEmiOnly->execute([$comp, $plan, $row['id']]);
            }
        }
        log_audit($pdo, $user['id'], $user['email'], 'emi_auto_detected', "scanned=$scanned, detected=$detected, tagged=$tagged");
        json_out(['ok' => true, 'scanned_count' => $scanned, 'detected_count' => $detected, 'tagged_count' => $tagged]);
    }

    if ($method === 'POST' && $route === '/transactions/bulk-tag') {
        $user = require_user($pdo, $secret, true, false);
        $b = get_json_body();
        $ids = $b['txn_ids'] ?? [];
        if (!is_array($ids) || empty($ids)) json_err('Select at least one transaction to bulk tag.');

        $tag_status = $b['tag_status'] ?? 'tagged';
        $cls = ($b['classification'] ?? 'company_expense') === 'business' ? 'company_expense' : ($b['classification'] ?? 'company_expense');
        $cid = !empty($b['company_id']) ? (int)$b['company_id'] : null;
        $pid = !empty($b['project_id']) ? (int)$b['project_id'] : null;
        $cname = null; $pname = null;
        if ($cls === 'personal') { $cid = null; $pid = null; $cname = 'Personal'; $pname = 'Personal'; }
        elseif ($cls === 'transfer') { $cid = null; $pid = null; $cname = 'Self / Contra'; $pname = 'Internal Transfer'; }
        else {
            if ($cid) { $cs = $pdo->prepare('SELECT name FROM companies WHERE id = ?'); $cs->execute([$cid]); $cname = ($cs->fetch()['name'] ?? null); }
            if ($pid) { $ps = $pdo->prepare('SELECT name FROM projects WHERE id = ?'); $ps->execute([$pid]); $pname = ($ps->fetch()['name'] ?? null); }
        }
        $desc = trim((string)($b['description'] ?? ''));
        if ($tag_status === 'tagged') {
            if (in_array($cls, ['company_expense', 'brother_advance'], true) && !$cid) json_err('Please select which Company this expense belongs to.');
            if ($desc === '') json_err('Please add a brief description for what these transactions are for.');
        }

        $now = utc_now();
        $updated = 0; $first_payee = '';
        $upSt = $pdo->prepare('UPDATE transactions SET tag_status=?, classification=?, company_id=?, company_name=?, project_id=?, project_name=?, expense_type=?, description=?, payment_mode=?, bill_available=?, bill_number=?, tagged_by=?, tagged_at=?, synced_to_sheet=0 WHERE id=?');
        foreach ($ids as $raw_id) {
            $tid = (int)$raw_id;
            $st = $pdo->prepare('SELECT * FROM transactions WHERE id = ?');
            $st->execute([$tid]);
            $txn = $st->fetch();
            if (!$txn) continue;
            if (!can_access_account($user, (int)$txn['bank_account_id'])) json_err('Access denied.', 403);
            if ($first_payee === '') $first_payee = (string)($txn['extracted_payee'] ?? '');
            $upSt->execute([
                $tag_status, $cls, $cid, $cname, $pid, $pname,
                trim((string)($b['expense_type'] ?? '')) ?: null, $desc ?: null,
                trim((string)($b['payment_mode'] ?? $txn['payment_mode'] ?? 'Other')),
                !empty($b['bill_available']) ? 1 : 0,
                trim((string)($b['bill_number'] ?? '')) ?: null,
                $user['id'], $now, $tid,
            ]);
            $updated++;
        }
        if (!empty($b['save_rule']) && $tag_status === 'tagged') {
            $pat = trim((string)($b['rule_pattern'] ?? $first_payee));
            if (strlen($pat) >= 2) {
                $pdo->prepare('INSERT INTO tagging_rules (match_pattern, classification, company_id, project_id, expense_type, default_description, payment_mode, bill_available, created_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)')
                    ->execute([$pat, $cls, $cid, $pid, trim((string)($b['expense_type'] ?? '')) ?: null, $desc ?: null, trim((string)($b['payment_mode'] ?? '')) ?: null, !empty($b['bill_available']) ? 1 : 0, $user['id'], $now]);
            }
        }
        log_audit($pdo, $user['id'], $user['email'], 'transactions_bulk_tagged', "count=$updated, class=$cls");
        json_out(['ok' => true, 'updated_count' => $updated]);
    }

    if ($method === 'PATCH' && preg_match('#^/transactions/(\d+)$#', $route, $m)) {
        $user = require_user($pdo, $secret, true, false);
        $tid = (int)$m[1];
        $b = get_json_body();
        $st = $pdo->prepare('SELECT * FROM transactions WHERE id = ?');
        $st->execute([$tid]);
        $txn = $st->fetch();
        if (!$txn) json_err('Transaction not found.', 404);
        if (!can_access_account($user, (int)$txn['bank_account_id'])) json_err('Access denied.', 403);

        $tag_status = $b['tag_status'] ?? 'tagged';
        $cls = ($b['classification'] ?? 'company_expense') === 'business' ? 'company_expense' : ($b['classification'] ?? 'company_expense');
        $cid = !empty($b['company_id']) ? (int)$b['company_id'] : null;
        $pid = !empty($b['project_id']) ? (int)$b['project_id'] : null;
        $cname = null; $pname = null;
        if ($cls === 'personal') { $cid = null; $pid = null; $cname = 'Personal'; $pname = 'Personal'; }
        elseif ($cls === 'transfer') { $cname = 'Self / Contra'; $pname = 'Internal Transfer'; }
        else {
            if ($cid) { $cs = $pdo->prepare('SELECT name FROM companies WHERE id = ?'); $cs->execute([$cid]); $cname = ($cs->fetch()['name'] ?? null); }
            if ($pid) { $ps = $pdo->prepare('SELECT name FROM projects WHERE id = ?'); $ps->execute([$pid]); $pname = ($ps->fetch()['name'] ?? null); }
        }
        $desc = trim((string)($b['description'] ?? ''));
        if ($tag_status === 'tagged') {
            if (in_array($cls, ['company_expense', 'brother_advance'], true) && !$cid) json_err('Please select which Company this expense belongs to.');
            if ($desc === '') json_err('Please add a brief description for what this transaction is for.');
        }

        $new_amt = isset($b['amount']) && (float)$b['amount'] > 0 ? round((float)$b['amount'], 2) : (float)$txn['amount'];
        $new_cur = strtoupper(trim((string)($b['original_currency'] ?? $txn['original_currency'] ?? 'INR')));
        $new_orig = isset($b['original_amount']) && (float)$b['original_amount'] > 0 ? round((float)$b['original_amount'], 2) : ((float)($txn['original_amount'] ?? $new_amt));
        $new_fx = ($new_orig > 0 && $new_cur !== 'INR') ? round($new_amt / $new_orig, 6) : 1.0;
        $now = utc_now();

        $pdo->prepare('UPDATE transactions SET tag_status=?, classification=?, company_id=?, company_name=?, project_id=?, project_name=?, expense_type=?, description=?, payment_mode=?, bill_available=?, bill_number=?, notes=?, amount=?, original_currency=?, original_amount=?, exchange_rate=?, tagged_by=?, tagged_at=?, synced_to_sheet=0 WHERE id=?')
            ->execute([
                $tag_status, $cls, $cid, $cname, $pid, $pname,
                trim((string)($b['expense_type'] ?? '')) ?: null, $desc ?: null,
                trim((string)($b['payment_mode'] ?? $txn['payment_mode'] ?? 'Other')),
                !empty($b['bill_available']) ? 1 : 0,
                trim((string)($b['bill_number'] ?? '')) ?: null,
                trim((string)($b['notes'] ?? '')) ?: null,
                $new_amt, $new_cur, $new_orig, $new_fx, $user['id'], $now, $tid,
            ]);

        if (!empty($b['save_rule']) && $tag_status === 'tagged') {
            $pat = trim((string)($b['rule_pattern'] ?? $txn['extracted_payee'] ?? ''));
            if (strlen($pat) >= 2) {
                $pdo->prepare('INSERT INTO tagging_rules (match_pattern, classification, company_id, project_id, expense_type, default_description, payment_mode, bill_available, created_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)')
                    ->execute([$pat, $cls, $cid, $pid, trim((string)($b['expense_type'] ?? '')) ?: null, $desc ?: null, trim((string)($b['payment_mode'] ?? '')) ?: null, !empty($b['bill_available']) ? 1 : 0, $user['id'], $now]);
            }
        }
        $uSt = $pdo->prepare('SELECT t.*, b.account_name, b.bank_name, b.account_kind, b.account_scope, s.filename AS statement_filename FROM transactions t JOIN bank_accounts b ON b.id = t.bank_account_id JOIN statements s ON s.id = t.statement_id WHERE t.id = ?');
        $uSt->execute([$tid]);
        json_out(['transaction' => $uSt->fetch()]);
    }

    if ($method === 'DELETE' && preg_match('#^/transactions/(\d+)$#', $route, $m)) {
        $user = require_user($pdo, $secret, true, false);
        $tid = (int)$m[1];
        $st = $pdo->prepare('SELECT * FROM transactions WHERE id = ?');
        $st->execute([$tid]);
        $txn = $st->fetch();
        if (!$txn) json_err('Transaction not found.', 404);
        if (!can_access_account($user, (int)$txn['bank_account_id'])) json_err('Access denied.', 403);
        $pdo->prepare('DELETE FROM transactions WHERE id = ?')->execute([$tid]);
        if (!empty($txn['bill_file_path']) && file_exists($txn['bill_file_path'])) @unlink($txn['bill_file_path']);
        json_out(['ok' => true]);
    }

    if ($method === 'POST' && preg_match('#^/transactions/(\d+)/bill$#', $route, $m)) {
        $user = require_user($pdo, $secret, true, false);
        $tid = (int)$m[1];
        if (empty($_FILES['file']) || $_FILES['file']['error'] !== UPLOAD_ERR_OK) json_err('Bill upload failed.');
        $orig = basename((string)$_FILES['file']['name']);
        $safe = preg_replace('/[^a-zA-Z0-9._-]/', '_', $orig);
        $dest = $BILLS_DIR . "/txn_{$tid}_{$safe}";
        move_uploaded_file($_FILES['file']['tmp_name'], $dest);
        $pdo->prepare('UPDATE transactions SET bill_available = 1, bill_file_path = ?, bill_drive_url = NULL, synced_to_sheet = 0 WHERE id = ?')->execute([$dest, $tid]);
        json_out(['ok' => true, 'bill_filename' => $orig]);
    }

    if ($method === 'GET' && preg_match('#^/transactions/(\d+)/bill$#', $route, $m)) {
        $user = require_user($pdo, $secret, true, false);
        $tid = (int)$m[1];
        $st = $pdo->prepare('SELECT bank_account_id, bill_file_path FROM transactions WHERE id = ?');
        $st->execute([$tid]);
        $txn = $st->fetch();
        if (!$txn || empty($txn['bill_file_path']) || !file_exists($txn['bill_file_path'])) {
            json_err('Bill file not found.', 404);
        }
        if (!can_access_account($user, (int)$txn['bank_account_id'])) {
            json_err('Access denied.', 403);
        }
        $path = $txn['bill_file_path'];
        $ext = strtolower((string)pathinfo($path, PATHINFO_EXTENSION));
        $mime = 'application/octet-stream';
        if ($ext === 'pdf') $mime = 'application/pdf';
        elseif ($ext === 'png') $mime = 'image/png';
        elseif ($ext === 'jpg' || $ext === 'jpeg') $mime = 'image/jpeg';
        header('Content-Type: ' . $mime);
        header('Content-Disposition: inline; filename="' . basename($path) . '"');
        header('Content-Length: ' . filesize($path));
        readfile($path);
        exit;
    }

    // Summary
    if ($method === 'GET' && $route === '/summary') {
        $user = require_user($pdo, $secret, true, false);
        $allowed = ($user['role'] === 'admin') ? null : $user['allowed_accounts'];
        json_out(build_summary_data($pdo, $_GET, $allowed));
    }

    // Import Edited Excel rows (parsed client-side by SheetJS)
    if ($method === 'POST' && $route === '/sync/import-parsed-excel') {
        $user = require_user($pdo, $secret, true, false);
        $b = get_json_body();
        $rows = $b['rows'] ?? [];
        $now = utc_now();
        $updated = 0; $unchanged = 0; $created_co = [];
        foreach ($rows as $r) {
            $tid = (int)($r['id'] ?? 0);
            if ($tid <= 0) continue;
            $st = $pdo->prepare('SELECT * FROM transactions WHERE id = ?');
            $st->execute([$tid]);
            $ex = $st->fetch();
            if (!$ex) continue;
            $cls = (string)($r['classification'] ?? $ex['classification']);
            $cname = trim((string)($r['company_name'] ?? ''));
            $pname = trim((string)($r['project_name'] ?? ''));
            $cid = $ex['company_id']; $pid = $ex['project_id'];
            if ($cls === 'personal') { $cid = null; $pid = null; $cname = 'Personal'; $pname = 'Personal'; }
            elseif ($cls === 'transfer') { $cid = null; $pid = null; $cname = 'Self / Contra'; $pname = 'Internal Transfer'; }
            elseif ($cname !== '') {
                $cs = $pdo->prepare('SELECT id, name FROM companies WHERE LOWER(name) = LOWER(?)');
                $cs->execute([$cname]);
                $cr = $cs->fetch();
                if ($cr) { $cid = (int)$cr['id']; $cname = $cr['name']; }
                else {
                    $pdo->prepare('INSERT INTO companies (name, code, is_active, created_at) VALUES (?, NULL, 1, ?)')->execute([$cname, $now]);
                    $cid = (int)$pdo->lastInsertId(); $created_co[] = $cname;
                }
            }
            $pdo->prepare('UPDATE transactions SET tag_status=?, classification=?, company_id=?, company_name=?, project_id=?, project_name=?, expense_type=?, description=?, payment_mode=?, bill_available=?, bill_number=?, tagged_by=?, tagged_at=?, synced_to_sheet=0 WHERE id=?')
                ->execute([
                    $r['tag_status'] ?? $ex['tag_status'], $cls, $cid, $cname ?: $ex['company_name'], $pid, $pname ?: $ex['project_name'],
                    $r['expense_type'] ?? $ex['expense_type'], $r['description'] ?? $ex['description'],
                    $r['payment_mode'] ?? $ex['payment_mode'], !empty($r['bill_available']) ? 1 : 0,
                    $r['bill_number'] ?? $ex['bill_number'], $user['id'], $now, $tid,
                ]);
            $updated++;
        }
        json_out(['ok' => true, 'updated_count' => $updated, 'unchanged_count' => $unchanged, 'created_companies' => $created_co]);
    }

    // Google Sync & Test (Apps Script + Service Account via cURL / OpenSSL)
    if ($method === 'POST' && $route === '/sync/test') {
        require_user($pdo, $secret, true, true);
        $s = [];
        foreach ($pdo->query('SELECT key, value FROM app_settings')->fetchAll() as $r) $s[$r['key']] = $r['value'] ?? '';
        $mode = $s['google_sync_mode'] ?? 'apps_script';
        $folder_id = trim((string)($s['google_drive_folder_id'] ?? '')) ?: DEFAULT_DRIVE_FOLDER_ID;
        if ($mode === 'service_account') {
            $sa_raw = trim((string)($s['service_account_json'] ?? ''));
            if ($sa_raw === '') json_err('Service Account JSON is empty.');
            $sa = json_decode($sa_raw, true);
            if (!is_array($sa) || empty($sa['client_email']) || empty($sa['private_key'])) {
                json_err('Invalid Service Account JSON.');
            }
            json_out(['ok' => true, 'message' => 'Service Account JSON is valid (' . $sa['client_email'] . '). Click Sync Now to verify Drive access on folder ' . $folder_id]);
        }
        $url = trim((string)($s['apps_script_url'] ?? '')) ?: DEFAULT_APPS_SCRIPT_URL;
        $ch = curl_init($url);
        curl_setopt_array($ch, [
            CURLOPT_RETURNTRANSFER => true,
            CURLOPT_POST => true,
            CURLOPT_FOLLOWLOCATION => true,
            CURLOPT_HTTPHEADER => ['Content-Type: application/json'],
            CURLOPT_POSTFIELDS => json_encode([
                'action' => 'ping',
                'secret' => $s['apps_script_secret'] ?? '',
                'folderId' => $folder_id,
            ]),
            CURLOPT_TIMEOUT => 25,
        ]);
        $resp = curl_exec($ch);
        $err = curl_error($ch);
        $http_code = (int)curl_getinfo($ch, CURLINFO_HTTP_CODE);
        curl_close($ch);
        if ($err) json_err("Connection failed: $err");
        $data = json_decode((string)$resp, true);
        if (!is_array($data)) json_err("Unexpected response (HTTP $http_code) from Apps Script. Make sure deployment 'Who has access' = Anyone.");
        if (empty($data['ok'])) json_err($data['error'] ?? 'Ping failed');
        json_out(['ok' => true, 'message' => $data['message'] ?? 'Connected!', 'folder_url' => $data['folderUrl'] ?? '']);
    }

    if ($method === 'POST' && $route === '/sync/restore-from-google') {
        $admin = require_user($pdo, $secret, true, true);
        $s = [];
        foreach ($pdo->query('SELECT key, value FROM app_settings')->fetchAll() as $r) $s[$r['key']] = $r['value'] ?? '';
        $folder_id = trim((string)($s['google_drive_folder_id'] ?? '')) ?: DEFAULT_DRIVE_FOLDER_ID;
        $url = trim((string)($s['apps_script_url'] ?? '')) ?: DEFAULT_APPS_SCRIPT_URL;
        $ch = curl_init($url);
        curl_setopt_array($ch, [
            CURLOPT_RETURNTRANSFER => true,
            CURLOPT_POST => true,
            CURLOPT_FOLLOWLOCATION => true,
            CURLOPT_HTTPHEADER => ['Content-Type: application/json'],
            CURLOPT_POSTFIELDS => json_encode([
                'action' => 'restore_latest',
                'secret' => $s['apps_script_secret'] ?? '',
                'folderId' => $folder_id,
            ]),
            CURLOPT_TIMEOUT => 60,
        ]);
        $resp = curl_exec($ch);
        $err = curl_error($ch);
        curl_close($ch);
        if ($err) json_err("Google restore failed: $err");
        $data = json_decode((string)$resp, true);
        if (empty($data['ok']) || empty($data['backupJson'])) {
            json_err($data['error'] ?? 'Cloud backup not found in Google Drive folder yet.');
        }
        $res = restore_backup_snapshot_php($pdo, $data['backupJson']);
        log_audit($pdo, $admin['id'], $admin['email'], 'google_restore', json_encode($res['restored']));
        json_out($res);
    }

    if ($method === 'POST' && $route === '/sync/google') {
        if (function_exists('set_time_limit')) @set_time_limit(180);
        $user = require_user($pdo, $secret, true, false);
        $b = get_json_body();
        $phase = strtolower(trim((string)($_GET['phase'] ?? ($b['phase'] ?? 'all'))));
        if (!in_array($phase, ['all', 'sheets', 'files'], true)) $phase = 'all';
        $include_files = !isset($_GET['include_files']) || !in_array(strtolower((string)$_GET['include_files']), ['0', 'false', 'no'], true);

        $s = [];
        foreach ($pdo->query('SELECT key, value FROM app_settings')->fetchAll() as $r) $s[$r['key']] = $r['value'] ?? '';
        if (($s['google_sync_mode'] ?? 'apps_script') === 'disabled') {
            json_err('Google Sync is disabled in Admin Settings.', 400);
        }

        $extract_id = function (string $val): string {
            $v = trim($val);
            if (preg_match('#/folders/([a-zA-Z0-9_-]+)#', $v, $m)) return $m[1];
            if (preg_match('#/spreadsheets/d/([a-zA-Z0-9_-]+)#', $v, $m)) return $m[1];
            return $v;
        };
        $clean_utf8 = function ($val) use (&$clean_utf8) {
            if (is_string($val)) {
                if (function_exists('mb_convert_encoding')) {
                    return mb_convert_encoding($val, 'UTF-8', 'UTF-8');
                }
                if (function_exists('iconv')) {
                    $c = @iconv('UTF-8', 'UTF-8//IGNORE', $val);
                    if ($c !== false) return $c;
                }
                return preg_replace('/[^\x09\x0A\x0D\x20-\x7E\x{00A0}-\x{FFFF}]/u', '', $val) ?? '';
            }
            if (is_array($val)) {
                $out = [];
                foreach ($val as $k => $v) {
                    $ck = is_string($k) ? $clean_utf8($k) : $k;
                    $out[$ck] = $clean_utf8($v);
                }
                return $out;
            }
            return $val;
        };
        $safe_json = function ($data) use ($clean_utf8): string {
            $flags = JSON_UNESCAPED_UNICODE | (defined('JSON_INVALID_UTF8_SUBSTITUTE') ? JSON_INVALID_UTF8_SUBSTITUTE : 0);
            $encoded = json_encode($data, $flags);
            if ($encoded === false) {
                $encoded = json_encode($clean_utf8($data), $flags);
            }
            if ($encoded === false || $encoded === '') {
                json_err('Failed to encode Google sync payload: ' . json_last_error_msg(), 500);
            }
            return $encoded;
        };
        $safe_tab_title = function (string $prefix, string $name, array &$used_titles): string {
            $raw = trim((string)preg_replace('/[\[\]\*\?:\/\\\\]/', '-', $prefix . $name));
            $utf8_cut = function (string $txt, int $len): string {
                if (function_exists('mb_substr')) return mb_substr($txt, 0, $len, 'UTF-8');
                if (preg_match_all('/./us', $txt, $chars)) return implode('', array_slice($chars[0], 0, $len));
                return substr(preg_replace('/[\x80-\xFF]/', '', $txt) ?? '', 0, $len);
            };
            $base = trim($utf8_cut($raw, 31)) ?: 'Sheet';
            $cand = $base;
            $idx = 2;
            while (isset($used_titles[strtolower($cand)])) {
                $suffix = " $idx";
                $cand = $utf8_cut($base, max(1, 31 - strlen($suffix))) . $suffix;
                $idx++;
            }
            $used_titles[strtolower($cand)] = true;
            return $cand;
        };

        $folder_id = $extract_id((string)($s['google_drive_folder_id'] ?? '')) ?: DEFAULT_DRIVE_FOLDER_ID;
        $sheet_id = $extract_id((string)($s['google_spreadsheet_id'] ?? '')) ?: DEFAULT_SPREADSHEET_ID;
        $url = trim((string)($s['apps_script_url'] ?? '')) ?: DEFAULT_APPS_SCRIPT_URL;

        $post_apps_script = function (array $payload) use ($url, $safe_json): array {
            $body_str = $safe_json($payload);
            $ch = curl_init($url);
            curl_setopt_array($ch, [
                CURLOPT_RETURNTRANSFER => true,
                CURLOPT_POST => true,
                CURLOPT_FOLLOWLOCATION => true,
                CURLOPT_HTTPHEADER => ['Content-Type: application/json', 'Expect:'],
                CURLOPT_POSTFIELDS => $body_str,
                CURLOPT_TIMEOUT => 120,
            ]);
            $resp = curl_exec($ch);
            $err = curl_error($ch);
            $http_code = (int)curl_getinfo($ch, CURLINFO_HTTP_CODE);
            curl_close($ch);
            if ($err) json_err("Apps Script sync failed: $err", 502);
            $data = json_decode((string)$resp, true);
            if (!is_array($data)) json_err("Unexpected response (HTTP $http_code) from Google Apps Script.", 502);
            if (empty($data['ok'])) json_err($data['error'] ?? 'Apps Script sync error', 502);
            return $data;
        };

        $ledger = $pdo->query("SELECT t.*, b.account_name, b.bank_name, s.filename AS statement_filename, u.name AS tagged_by_name FROM transactions t JOIN bank_accounts b ON b.id = t.bank_account_id JOIN statements s ON s.id = t.statement_id LEFT JOIN users u ON u.id = t.tagged_by ORDER BY t.txn_date DESC, t.id DESC")->fetchAll();
        $build_all_sheets = function () use ($pdo, $ledger, $clean_utf8, $safe_tab_title): array {
            $summary = build_summary_data($pdo, [], null);
            $ov = $summary['overview'] ?? [];
            $now = utc_now();
            $sum_rows = [
                ['Accounting Bucket / Metric', 'Txn Count', 'Outflow (Debit)', 'Inflow (Credit)', 'CA Note'],
                ['Last Synced (UTC)', '', $now, '', 'Auto-updated from AccountsFlow'],
                ['Paid for Company Expense', (int)($ov['company_expense_count'] ?? 0), round((float)($ov['company_expense_debits'] ?? 0), 2), round((float)($ov['company_expense_credits'] ?? 0), 2), 'Direct company expenses'],
                ['Gave Brother for Company Expense', (int)($ov['brother_advance_count'] ?? 0), round((float)($ov['brother_advance_debits'] ?? 0), 2), round((float)($ov['brother_advance_credits'] ?? 0), 2), 'Brother imprest / advance'],
                ['Personal Expense', (int)($ov['personal_count'] ?? 0), round((float)($ov['personal_debits'] ?? 0), 2), round((float)($ov['personal_credits'] ?? 0), 2), 'Excluded from business P&L'],
                ['Untagged Remaining', (int)($ov['untagged_count'] ?? 0), 0.0, 0.0, 'Pending tagging'],
                ['Missing Business Bills', (int)($ov['business_bills_missing_count'] ?? 0), round((float)($ov['business_bills_missing_amount'] ?? 0), 2), 0.0, 'Business debits missing bills'],
            ];

            $headers = ['Txn ID', 'Date', 'Account Name', 'Bank', 'Transaction Bucket', 'Company', 'Project', 'Expense Type', 'Description / Purpose', 'Payee / Party', 'Direction', 'Debit', 'Credit', 'Balance', 'Paid By', 'Bill Available', 'Bill Number', 'Bill Drive Link', 'Reference / UTR', 'UPI ID', 'Raw Bank Narration', 'Tag Status', 'Tagged By', 'Tagged At', 'Statement File', 'Orig Currency', 'Orig Amount'];
            $to_row = function ($r) use ($clean_utf8) {
                $deb = $r['direction'] === 'DEBIT';
                return $clean_utf8([
                    $r['id'],
                    $r['txn_date'] ?? '',
                    $r['account_name'] ?? '',
                    $r['bank_name'] ?? '',
                    bucket_label($r['classification']),
                    $r['company_name'] ?: ($r['classification'] === 'personal' ? 'Personal' : ''),
                    $r['project_name'] ?: '',
                    $r['expense_type'] ?: '',
                    $r['description'] ?: '',
                    $r['extracted_payee'] ?: '',
                    $r['direction'] ?? 'DEBIT',
                    $deb ? round((float)$r['amount'], 2) : 0.0,
                    !$deb ? round((float)$r['amount'], 2) : 0.0,
                    $r['closing_balance'] ?? '',
                    $r['payment_mode'] ?: '',
                    $r['bill_available'] ? 'Yes' : 'No',
                    $r['bill_number'] ?: '',
                    $r['bill_drive_url'] ?: '',
                    $r['reference_no'] ?: '',
                    $r['upi_id'] ?: '',
                    $r['raw_narration'] ?? '',
                    ucfirst((string)($r['tag_status'] ?: 'untagged')),
                    $r['tagged_by_name'] ?: '',
                    $r['tagged_at'] ?: '',
                    $r['statement_filename'] ?: '',
                    $r['original_currency'] ?: 'INR',
                    $r['original_amount'] ?? $r['amount'],
                ]);
            };
            $master = array_values(array_map($to_row, $ledger));
            $co_rows = array_values(array_map($to_row, array_filter($ledger, function ($x) { return in_array($x['classification'], ['company_expense', 'business'], true); })));
            $bro_rows = array_values(array_map($to_row, array_filter($ledger, function ($x) { return $x['classification'] === 'brother_advance'; })));
            $per_rows = array_values(array_map($to_row, array_filter($ledger, function ($x) { return $x['classification'] === 'personal'; })));
            $cc_rows = array_values(array_map($to_row, array_filter($ledger, function ($x) { return $x['classification'] === 'transfer'; })));
            $miss_rows = array_values(array_map($to_row, array_filter($ledger, function ($x) { return in_array($x['classification'], ['company_expense', 'brother_advance', 'business'], true) && $x['direction'] === 'DEBIT' && empty($x['bill_available']) && $x['tag_status'] === 'tagged'; })));
            $cp_rows = array_merge([['Company', 'Project', 'Txns', 'Total Debit', 'Total Credit']], array_map(function ($p) use ($clean_utf8) {
                return $clean_utf8([$p['company_name'], $p['project_name'], (int)$p['txn_count'], round((float)$p['total_debit'], 2), round((float)$p['total_credit'], 2)]);
            }, $summary['by_project'] ?? []));

            $sheets_out = [
                'CA Summary' => $sum_rows,
                'Master Ledger (Editable)' => array_merge([$headers], $master),
                'Company Expenses' => array_merge([$headers], $co_rows),
                'Brother Advances' => array_merge([$headers], $bro_rows),
                'Personal Transactions' => array_merge([$headers], $per_rows),
                'CC Bills & Transfers' => array_merge([$headers], $cc_rows),
                'By Company & Project' => $cp_rows,
                'Missing Bills Schedule' => array_merge([$headers], $miss_rows),
            ];
            $used_titles = [];
            foreach (array_keys($sheets_out) as $t) $used_titles[strtolower($t)] = true;
            foreach ($pdo->query('SELECT id, account_name, account_kind FROM bank_accounts ORDER BY account_kind ASC, id ASC')->fetchAll() as $acc) {
                $prefix = $acc['account_kind'] === 'credit_card' ? 'Card - ' : ($acc['account_kind'] === 'paytm' ? 'Paytm - ' : ($acc['account_kind'] === 'cred' ? 'CRED - ' : 'Bank - '));
                $tab = $safe_tab_title($prefix, (string)$acc['account_name'], $used_titles);
                $rows = array_values(array_map($to_row, array_filter($ledger, function ($x) use ($acc) { return (int)$x['bank_account_id'] === (int)$acc['id']; })));
                $sheets_out[$tab] = array_merge([$headers], $rows);
            }
            return $sheets_out;
        };

        $chunk_sheets = function (array $all_sheets): array {
            $batches = [];
            $cur = [];
            $cur_rows = 0;
            foreach ($all_sheets as $tab_name => $rows) {
                $rlen = count($rows);
                if (!empty($cur) && (count($cur) >= 4 || ($cur_rows + $rlen) > 800)) {
                    $batches[] = $cur;
                    $cur = [];
                    $cur_rows = 0;
                }
                $cur[$tab_name] = $rows;
                $cur_rows += $rlen;
            }
            if (!empty($cur)) $batches[] = $cur;
            return !empty($batches) ? $batches : [[]];
        };

        $sheets_input = $b['sheets'] ?? null;
        $all_sheets = is_array($sheets_input) ? $sheets_input : $build_all_sheets();
        $ret_sheet_id = $sheet_id;
        $sheet_url = '';
        $folder_url = '';

        // Phase 1: Always populate Google Sheet tabs & backup snapshot cleanly in right-sized batches first
        if ($phase === 'all' || $phase === 'sheets') {
            $backup_snap = export_backup_snapshot_php($pdo);
            $backup_json_str = $safe_json($backup_snap);
            $batches = $chunk_sheets($all_sheets);
            foreach ($batches as $idx => $batch_sheets) {
                $payload = [
                    'action' => 'sync_all',
                    'secret' => $s['apps_script_secret'] ?? '',
                    'folderId' => $folder_id,
                    'spreadsheetId' => $ret_sheet_id,
                    'sheets' => $batch_sheets,
                ];
                if ($idx === 0) $payload['backupSnapshotJson'] = $backup_json_str;
                $data = $post_apps_script($payload);
                $ret_sheet_id = trim((string)($data['spreadsheetId'] ?? '')) ?: $ret_sheet_id;
                $sheet_url = $data['spreadsheetUrl'] ?? $sheet_url;
                $folder_url = $data['folderUrl'] ?? $folder_url;
            }
        }

        // Phase 2: Upload pending statements & bills without blocking Google Sheets
        $uploaded_stmts = 0;
        $uploaded_bills = 0;
        $remaining_files = 0;
        if (($phase === 'all' || $phase === 'files') && $include_files) {
            $resolve_upload = function ($stored_path, $fallback_dir) {
                if ($stored_path && file_exists($stored_path)) return $stored_path;
                $alt = $fallback_dir . '/' . basename((string)$stored_path);
                return ($stored_path && file_exists($alt)) ? $alt : null;
            };

            $stmt_files = [];
            $file_bytes = 0;
            $max_batch_bytes = 2 * 1024 * 1024;
            foreach ($pdo->query("SELECT s.id, s.filename, s.stored_path, b.account_name FROM statements s JOIN bank_accounts b ON b.id = s.bank_account_id WHERE (s.drive_file_url IS NULL OR s.drive_file_url = '') ORDER BY s.id ASC")->fetchAll() as $r) {
                $path = $resolve_upload($r['stored_path'], $STATEMENTS_DIR);
                if (!$path) continue;
                $sz = filesize($path);
                if ($sz <= 0 || $sz > 3 * 1024 * 1024) continue;
                if (count($stmt_files) < 3 && ($file_bytes + $sz) <= $max_batch_bytes) {
                    $file_bytes += $sz;
                    $stmt_files[] = $clean_utf8(['statement_id' => (int)$r['id'], 'filename' => $r['filename'], 'subfolder' => 'Bank Statements/' . $r['account_name'], 'content_base64' => base64_encode((string)file_get_contents($path)), 'mime_type' => 'application/octet-stream']);
                } else {
                    $remaining_files++;
                }
            }
            $bill_files = [];
            foreach ($pdo->query("SELECT t.id, t.bill_file_path, t.classification, COALESCE(t.company_name, 'Personal') AS company_name, t.txn_date FROM transactions t WHERE t.bill_file_path IS NOT NULL AND t.bill_file_path != '' AND (t.bill_drive_url IS NULL OR t.bill_drive_url = '') ORDER BY t.id ASC")->fetchAll() as $r) {
                $path = $resolve_upload($r['bill_file_path'], $BILLS_DIR);
                if (!$path) continue;
                $sz = filesize($path);
                if ($sz <= 0 || $sz > 3 * 1024 * 1024) continue;
                if (count($bill_files) < 5 && ($file_bytes + $sz) <= $max_batch_bytes) {
                    $file_bytes += $sz;
                    $folder = $r['classification'] === 'brother_advance' ? 'Brother Advances' : $r['company_name'];
                    $bill_files[] = $clean_utf8(['txn_id' => (int)$r['id'], 'filename' => "txn_{$r['id']}_{$r['txn_date']}_" . basename($path), 'subfolder' => "Bills/$folder", 'content_base64' => base64_encode((string)file_get_contents($path)), 'mime_type' => 'application/octet-stream']);
                } else {
                    $remaining_files++;
                }
            }

            if (!empty($stmt_files) || !empty($bill_files)) {
                $file_data = $post_apps_script([
                    'action' => 'sync_all',
                    'secret' => $s['apps_script_secret'] ?? '',
                    'folderId' => $folder_id,
                    'spreadsheetId' => $ret_sheet_id,
                    'sheets' => (object)[],
                    'statementFiles' => $stmt_files,
                    'billFiles' => $bill_files,
                ]);
                $ret_sheet_id = trim((string)($file_data['spreadsheetId'] ?? '')) ?: $ret_sheet_id;
                $sheet_url = $file_data['spreadsheetUrl'] ?? $sheet_url;
                $folder_url = $file_data['folderUrl'] ?? $folder_url;
                foreach ($file_data['uploadedStatements'] ?? [] as $it) {
                    $uploaded_stmts++;
                    $pdo->prepare('UPDATE statements SET drive_file_id = ?, drive_file_url = ? WHERE id = ?')->execute([$it['fileId'] ?? '', $it['fileUrl'] ?? '', $it['statement_id']]);
                }
                foreach ($file_data['uploadedBills'] ?? [] as $it) {
                    $uploaded_bills++;
                    $pdo->prepare('UPDATE transactions SET bill_drive_url = ? WHERE id = ?')->execute([$it['fileUrl'] ?? '', $it['txn_id']]);
                }
                if ($uploaded_bills > 0) {
                    $ledger = $pdo->query("SELECT t.*, b.account_name, b.bank_name, s.filename AS statement_filename, u.name AS tagged_by_name FROM transactions t JOIN bank_accounts b ON b.id = t.bank_account_id JOIN statements s ON s.id = t.statement_id LEFT JOIN users u ON u.id = t.tagged_by ORDER BY t.txn_date DESC, t.id DESC")->fetchAll();
                    foreach ($chunk_sheets($build_all_sheets()) as $batch_sheets) {
                        $post_apps_script([
                            'action' => 'sync_all',
                            'secret' => $s['apps_script_secret'] ?? '',
                            'folderId' => $folder_id,
                            'spreadsheetId' => $ret_sheet_id,
                            'sheets' => $batch_sheets,
                        ]);
                    }
                }
            }
        }

        $now = utc_now();
        if ($ret_sheet_id !== '') {
            $pdo->prepare("INSERT OR REPLACE INTO app_settings (key, value) VALUES ('google_spreadsheet_id', ?)")->execute([$ret_sheet_id]);
        }
        if ($phase === 'all' || $phase === 'sheets') {
            $pdo->prepare('UPDATE transactions SET synced_to_sheet = 1, synced_at = ?')->execute([$now]);
        }
        $tab_count = count($all_sheets);
        $msg = $phase === 'sheets'
            ? ('Synced ' . count($ledger) . " transactions across $tab_count Google Sheet tabs + cloud backup!")
            : ($phase === 'files'
                ? "Uploaded $uploaded_stmts statement(s) & $uploaded_bills bill(s) to Google Drive!"
                : ('Synced ' . count($ledger) . " transactions across $tab_count Google Sheet tabs, files & cloud backup!"));
        $pdo->prepare("INSERT OR REPLACE INTO app_settings (key, value) VALUES ('last_sync_at', ?)")->execute([$now]);
        $pdo->prepare("INSERT OR REPLACE INTO app_settings (key, value) VALUES ('last_sync_status', ?)")->execute([$msg]);
        log_audit($pdo, $user['id'], $user['email'], 'google_sync', $msg);
        json_out([
            'ok' => true,
            'phase' => $phase,
            'message' => $msg,
            'synced_rows' => count($ledger),
            'synced_tabs' => $tab_count,
            'uploaded_statements' => $uploaded_stmts,
            'uploaded_bills' => $uploaded_bills,
            'remaining_files' => $remaining_files,
            'spreadsheet_id' => $ret_sheet_id,
            'spreadsheet_url' => $sheet_url ?: ($ret_sheet_id ? "https://docs.google.com/spreadsheets/d/$ret_sheet_id/edit" : ''),
            'folder_url' => $folder_url,
        ]);
    }

    json_err("Endpoint not found: $method $route", 404);
} catch (Throwable $e) {
    json_err('Server error: ' . $e->getMessage(), 500);
}

/**
 * AccountsFlow - Google Sheets & Google Drive Sync Bridge (Auto-Sheet + Full Backup/Restore)
 *
 * Pre-configured Google Drive Folder: 1jMuTAE25-zPk0D2SN02jG3svLHfdS9mI
 *
 * Setup (1 minute, one-time):
 * 1. Go to https://script.google.com -> New project (or open any Sheet -> Extensions -> Apps Script).
 * 2. Paste this entire file into Code.gs and Save.
 * 3. Click Deploy -> New deployment -> Select type: Web app
 *    - Execute as: Me
 *    - Who has access: Anyone
 * 4. Copy the Web App URL (ends with /exec) and paste it into AccountsFlow -> Admin -> Google Drive & Sheets.
 *    Spreadsheet ID is OPTIONAL — AccountsFlow automatically creates "AccountsFlow Master Ledger"
 *    inside your connected Google Drive folder on first sync!
 */

var DEFAULT_FOLDER_ID = "1jMuTAE25-zPk0D2SN02jG3svLHfdS9mI";
var DEFAULT_SPREADSHEET_ID = "1ADh2nzdS4z8w6gUpxfKloh7P-7qulSO_cFjBiJVmlyY";
var DEFAULT_SHEET_TITLE = "AccountsFlow Master Ledger";
var BACKUP_FILENAME = "AccountsFlow_Full_Backup.json";

function doPost(e) {
  try {
    var payload = JSON.parse((e && e.postData && e.postData.contents) || "{}");
    var expectedSecret = PropertiesService.getScriptProperties().getProperty("ACCOUNTSFLOW_SECRET") || "";
    if (expectedSecret && payload.secret !== expectedSecret) {
      return jsonResponse({ ok: false, error: "Invalid sync secret" });
    }

    var folderId = (payload.folderId || "").trim() || DEFAULT_FOLDER_ID;
    var rootFolder = folderId ? DriveApp.getFolderById(folderId) : null;

    if (payload.action === "ping") {
      return jsonResponse({
        ok: true,
        message: "Apps Script bridge is connected to Drive folder!",
        folderUrl: rootFolder ? rootFolder.getUrl() : ""
      });
    }

    if (payload.action === "restore_latest") {
      if (!rootFolder) {
        return jsonResponse({ ok: false, error: "Google Drive Folder ID missing." });
      }
      var backupFolder = getOrCreateNestedFolder(rootFolder, "Backups");
      var existing = backupFolder.getFilesByName(BACKUP_FILENAME);
      if (!existing.hasNext()) {
        return jsonResponse({ ok: false, error: "No cloud backup file found yet in Backups/" + BACKUP_FILENAME });
      }
      var file = existing.next();
      var raw = file.getBlob().getDataAsString("UTF-8");
      var parsed = JSON.parse(raw);
      return jsonResponse({
        ok: true,
        backupJson: parsed,
        backupFileUrl: file.getUrl(),
        updatedAt: file.getLastUpdated().toISOString()
      });
    }

    var ssId = (payload.spreadsheetId || "").trim() || DEFAULT_SPREADSHEET_ID;
    var ss = null;
    if (ssId) {
      ss = SpreadsheetApp.openById(ssId);
    } else if (rootFolder) {
      var foundSheets = rootFolder.getFilesByName(DEFAULT_SHEET_TITLE);
      while (foundSheets.hasNext()) {
        var f = foundSheets.next();
        if (f.getMimeType() === MimeType.GOOGLE_SHEETS && !f.isTrashed()) {
          ss = SpreadsheetApp.openById(f.getId());
          break;
        }
      }
      if (!ss) {
        ss = SpreadsheetApp.create(DEFAULT_SHEET_TITLE);
        var createdFile = DriveApp.getFileById(ss.getId());
        createdFile.moveTo(rootFolder);
      }
    } else {
      ss = SpreadsheetApp.getActiveSpreadsheet();
    }

    if (!ss) {
      return jsonResponse({ ok: false, error: "Could not open or create Google Spreadsheet." });
    }

    var uploadedStatements = [];
    var uploadedBills = [];

    if (rootFolder) {
      if (payload.statementFiles && payload.statementFiles.length) {
        payload.statementFiles.forEach(function (item) {
          var folder = getOrCreateNestedFolder(rootFolder, item.subfolder || "Bank Statements");
          var blob = Utilities.newBlob(
            Utilities.base64Decode(item.content_base64),
            item.mime_type || "application/octet-stream",
            item.filename
          );
          var file = upsertFileInFolder(folder, item.filename, blob);
          uploadedStatements.push({
            statement_id: item.statement_id,
            fileId: file.getId(),
            fileUrl: file.getUrl()
          });
        });
      }

      if (payload.billFiles && payload.billFiles.length) {
        payload.billFiles.forEach(function (item) {
          var folder = getOrCreateNestedFolder(rootFolder, item.subfolder || "Bills");
          var blob = Utilities.newBlob(
            Utilities.base64Decode(item.content_base64),
            item.mime_type || "application/octet-stream",
            item.filename
          );
          var file = upsertFileInFolder(folder, item.filename, blob);
          uploadedBills.push({
            txn_id: item.txn_id,
            fileId: file.getId(),
            fileUrl: file.getUrl()
          });
        });
      }

      if (payload.summaryWorkbookBase64) {
        var sumFolder = getOrCreateNestedFolder(rootFolder, "Summaries");
        var sumName = payload.summaryWorkbookName || "Accounts_Summary.xlsx";
        var sumBlob = Utilities.newBlob(
          Utilities.base64Decode(payload.summaryWorkbookBase64),
          "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
          sumName
        );
        upsertFileInFolder(sumFolder, sumName, sumBlob);
      }

      if (payload.backupSnapshotJson) {
        var bkpFolder = getOrCreateNestedFolder(rootFolder, "Backups");
        var bkpText = typeof payload.backupSnapshotJson === "string"
          ? payload.backupSnapshotJson
          : JSON.stringify(payload.backupSnapshotJson);
        var bkpBlob = Utilities.newBlob(bkpText, "application/json", BACKUP_FILENAME);
        upsertFileInFolder(bkpFolder, BACKUP_FILENAME, bkpBlob);
      }
    }

    var sheetsData = payload.sheets || {};
    Object.keys(sheetsData).forEach(function (tabName) {
      var rows = sheetsData[tabName];
      if (!rows || !rows.length) return;
      var sheet = ss.getSheetByName(tabName) || ss.insertSheet(tabName);
      sheet.clearContents();
      sheet.getRange(1, 1, rows.length, rows[0].length).setValues(rows);
      var headerRange = sheet.getRange(1, 1, 1, rows[0].length);
      headerRange.setBackground("#0F172A").setFontColor("#FFFFFF").setFontWeight("bold");
      sheet.setFrozenRows(1);
    });

    return jsonResponse({
      ok: true,
      uploadedStatements: uploadedStatements,
      uploadedBills: uploadedBills,
      spreadsheetId: ss.getId(),
      spreadsheetUrl: ss.getUrl(),
      folderUrl: rootFolder ? rootFolder.getUrl() : ""
    });
  } catch (err) {
    return jsonResponse({ ok: false, error: err.toString() });
  }
}

function upsertFileInFolder(folder, filename, blob) {
  var iter = folder.getFilesByName(filename);
  while (iter.hasNext()) {
    var existing = iter.next();
    if (!existing.isTrashed()) {
      existing.setTrashed(true);
    }
  }
  return folder.createFile(blob);
}

function getOrCreateNestedFolder(rootFolder, pathStr) {
  var current = rootFolder;
  pathStr.split("/").forEach(function (part) {
    var clean = part.trim();
    if (!clean) return;
    var iter = current.getFoldersByName(clean);
    current = iter.hasNext() ? iter.next() : current.createFolder(clean);
  });
  return current;
}

function jsonResponse(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(ContentService.MimeType.JSON);
}

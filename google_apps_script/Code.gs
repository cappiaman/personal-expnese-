/**
 * AccountsFlow - Google Sheets & Google Drive Sync Bridge
 *
 * Setup:
 * 1. Open your Google Spreadsheet -> Extensions -> Apps Script.
 * 2. Paste this entire file into Code.gs and save.
 * 3. Deploy -> New deployment -> Type: Web app
 *    - Execute as: Me
 *    - Who has access: Anyone
 * 4. Copy the Web App URL into AccountsFlow -> Admin Settings -> Google Apps Script URL.
 *    (Also paste your Google Drive Folder ID and Spreadsheet ID.)
 */

function doPost(e) {
  try {
    var payload = JSON.parse(e.postData.contents);
    var expectedSecret = PropertiesService.getScriptProperties().getProperty("ACCOUNTSFLOW_SECRET") || "";
    if (expectedSecret && payload.secret !== expectedSecret) {
      return jsonResponse({ ok: false, error: "Invalid sync secret" });
    }

    if (payload.action === "ping") {
      return jsonResponse({ ok: true, message: "Apps Script bridge is connected!" });
    }

    var ssId = payload.spreadsheetId;
    var ss = ssId ? SpreadsheetApp.openById(ssId) : SpreadsheetApp.getActiveSpreadsheet();
    if (!ss) {
      return jsonResponse({ ok: false, error: "Spreadsheet not found. Check Spreadsheet ID." });
    }

    var rootFolder = payload.folderId ? DriveApp.getFolderById(payload.folderId) : null;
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
          var file = folder.createFile(blob);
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
          var file = folder.createFile(blob);
          uploadedBills.push({
            txn_id: item.txn_id,
            fileId: file.getId(),
            fileUrl: file.getUrl()
          });
        });
      }

      if (payload.summaryWorkbookBase64) {
        var sumFolder = getOrCreateNestedFolder(rootFolder, "Summaries");
        var sumBlob = Utilities.newBlob(
          Utilities.base64Decode(payload.summaryWorkbookBase64),
          "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
          payload.summaryWorkbookName || "Accounts_Summary.xlsx"
        );
        sumFolder.createFile(sumBlob);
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
      sheet.autoResizeColumns(1, rows[0].length);
    });

    return jsonResponse({
      ok: true,
      uploadedStatements: uploadedStatements,
      uploadedBills: uploadedBills,
      spreadsheetUrl: ss.getUrl(),
      folderUrl: rootFolder ? rootFolder.getUrl() : ""
    });
  } catch (err) {
    return jsonResponse({ ok: false, error: err.toString() });
  }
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

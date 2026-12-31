/**
 * 프로본부 모닝 브리프 · 👍👎 피드백 + 개선 요청 저장 (Google Apps Script 웹 앱)
 *
 * 설치: 구글 시트 → 확장 프로그램 → Apps Script → 이 코드 전체 붙여넣기 → 저장
 *       프로젝트 설정 → 스크립트 속성에 READ_KEY 추가 (아무 긴 문자열, GitHub Secret FEEDBACK_KEY와 같게)
 *       배포 → 새 배포 → 유형: 웹 앱 / 실행: 나 / 액세스: 모든 사용자 → 배포 → 웹 앱 URL 복사
 */
const SHEET = "likes";

function sheet_() {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  let sh = ss.getSheetByName(SHEET);
  if (!sh) {
    sh = ss.insertSheet(SHEET);
    sh.appendRow(["시각", "종류", "브리프 날짜", "카테고리", "제목", "링크", "언론사", "기기ID"]);
  }
  return sh;
}

function reqSheet_() {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  let sh = ss.getSheetByName("requests");
  if (!sh) {
    sh = ss.insertSheet("requests");
    sh.appendRow(["시각", "이름/부서", "요청 내용", "기기ID"]);
  }
  return sh;
}

function subSheet_() {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  let sh = ss.getSheetByName("subscribe");
  if (!sh) {
    sh = ss.insertSheet("subscribe");
    sh.appendRow(["시각", "요청", "이름", "메일", "카테고리 순서", "기기ID"]);
  }
  return sh;
}

function useSheet_() {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  let sh = ss.getSheetByName("usage");
  if (!sh) {
    sh = ss.insertSheet("usage");
    sh.appendRow(["시각", "종류", "기기ID", "날짜", "카테고리", "제목", "링크", "앱", "모바일"]);
  }
  return sh;
}

// 사이트에서 누를 때마다 한 줄 기록 (like / unlike / dislike / undislike), 개선 요청은 requests 탭에
function doPost(e) {
  try {
    const d = JSON.parse(e.postData.contents);
    if (d.t === "visit" || d.t === "open") {   // 사용 통계 (익명 기기ID만)
      useSheet_().appendRow([new Date(), d.t, String(d.uid || "").slice(0, 40), String(d.d || "").slice(0, 10),
        String(d.cat || "").slice(0, 30), String(d.title || "").slice(0, 120), String(d.link || "").slice(0, 500), d.app ? 1 : 0, d.mob ? 1 : 0]);
      return ContentService.createTextOutput("ok");
    }
    if (d.t === "subscribe") {
      const email = String(d.email || "").trim().toLowerCase().slice(0, 120);
      if (/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) {
        subSheet_().appendRow([new Date(), d.act === "remove" ? "remove" : "add", String(d.name || "").slice(0, 30), email,
          JSON.stringify(Array.isArray(d.order) ? d.order.slice(0, 40) : []), String(d.uid || "").slice(0, 40)]);
      }
      return ContentService.createTextOutput("ok");
    }
    if (d.t === "request") {
      const txt = String(d.text || "").trim().slice(0, 2000);
      if (txt) reqSheet_().appendRow([new Date(), String(d.name || "").slice(0, 60), txt, String(d.uid || "").slice(0, 40)]);
      return ContentService.createTextOutput("ok");
    }
    const type = ["like", "unlike", "dislike", "undislike"].indexOf(d.t) >= 0 ? d.t : "like";
    const cut = (v, n) => String(v || "").slice(0, n);
    sheet_().appendRow([new Date(), type, cut(d.d, 10), cut(d.cat, 40), cut(d.title, 300), cut(d.link, 600), cut(d.outlet, 60), cut(d.uid, 40)]);
    return ContentService.createTextOutput("ok");
  } catch (err) {
    return ContentService.createTextOutput("error");
  }
}

// GitHub Actions가 리포트를 만들 때 읽어 감 (READ_KEY가 맞을 때만)
function doGet(e) {
  const key = PropertiesService.getScriptProperties().getProperty("READ_KEY");
  if (!key || !e.parameter || e.parameter.key !== key) {
    return ContentService.createTextOutput(JSON.stringify({ error: "forbidden" })).setMimeType(ContentService.MimeType.JSON);
  }
  if (e.parameter.what === "usage") {   // since=YYYY-MM-DD 이후만
    const since = String(e.parameter.since || "");
    const rows = useSheet_().getDataRange().getValues().slice(1)
      .map(r => ({ ts: r[0] instanceof Date ? r[0].toISOString() : String(r[0]), t: String(r[1]), uid: String(r[2]),
        d: r[3] instanceof Date ? Utilities.formatDate(r[3], "Asia/Seoul", "yyyy-MM-dd") : String(r[3]),
        cat: String(r[4] || ""), title: String(r[5] || ""), link: String(r[6] || ""), app: Number(r[7]) || 0, mob: Number(r[8]) || 0 }))
      .filter(r => !since || r.ts.slice(0, 10) >= since);
    return ContentService.createTextOutput(JSON.stringify({ usage: rows })).setMimeType(ContentService.MimeType.JSON);
  }
  if (e.parameter.what === "subscribe") {
    const subs = subSheet_().getDataRange().getValues().slice(1).map(r => ({
      ts: r[0] instanceof Date ? r[0].toISOString() : String(r[0]), act: String(r[1] || "add"), name: String(r[2] || ""),
      email: String(r[3] || ""), order: (() => { try { return JSON.parse(r[4] || "[]"); } catch (x) { return []; } })()
    }));
    return ContentService.createTextOutput(JSON.stringify({ subscribe: subs })).setMimeType(ContentService.MimeType.JSON);
  }
  if (e.parameter.what === "requests") {
    const reqs = reqSheet_().getDataRange().getValues().slice(1).map(r => ({
      ts: r[0] instanceof Date ? r[0].toISOString() : String(r[0]), name: String(r[1] || ""), text: String(r[2] || ""), uid: String(r[3] || "")
    }));
    return ContentService.createTextOutput(JSON.stringify({ requests: reqs })).setMimeType(ContentService.MimeType.JSON);
  }
  const rows = sheet_().getDataRange().getValues().slice(1).map(r => ({
    ts: r[0] instanceof Date ? r[0].toISOString() : String(r[0]), t: r[1], d: r[2] instanceof Date ? Utilities.formatDate(r[2], "Asia/Seoul", "yyyy-MM-dd") : String(r[2]), cat: r[3], title: r[4], link: r[5], outlet: r[6], uid: r[7]
  }));
  return ContentService.createTextOutput(JSON.stringify({ rows })).setMimeType(ContentService.MimeType.JSON);
}

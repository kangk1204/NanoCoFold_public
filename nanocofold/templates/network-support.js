/* This tab only. Never keep request bodies, URLs, error strings or credentials. */
"use strict";
globalThis.NCFSupport = (() => {
  const history = [];
  const text = (ko, en) => I18N.language === "ko" ? ko : en;
  const label = path => {
    if (path.startsWith("/api/environment/")) return "ENV";
    if (path.startsWith("/api/submissions/")) return "RECEIPT";
    if (path.startsWith("/api/jobs")) return "JOBS";
    if (path.startsWith("/api/inputs")) return "INPUT";
    if (path.startsWith("/api/setup")) return "INSTALL";
    if (path.startsWith("/api/support")) return "SUPPORT";
    return "API";
  };
  const localReasons = {
    storage_busy: ["저장소가 다른 요청을 처리 중입니다.", "Storage is busy."],
    storage_full: ["서버의 저장 공간이 부족합니다.", "Server storage is full."],
    storage_permission: ["저장 폴더 접근 권한이 없습니다.", "Storage permission denied."],
    storage_error: ["서버 저장소를 확인하세요.", "Check server storage."],
  };
  function observe(path, started, status, aborted, invalidJSON, errorData, write) {
    const scope = label(path);
    const http = Number.isInteger(status) && status >= 100 && status <= 599 ? status : 0;
    const e = errorData?.network;
    const external = e?.service === "PDB" && /^(UNEXPECTED_HTML|INVALID_RESPONSE|PROXY|DNS|TLS_CERT|TLS_EXPIRED|TLS_NOT_YET_VALID|TLS_ISSUER|TLS_HOSTNAME|TLS|HTTP_[345]\d\d|REFUSED|RESET|NO_ROUTE|TIMEOUT)$/.test(e.code);
    const code = external ? e.code : Object.hasOwn(localReasons, errorData?.code) ? errorData.code
      : aborted ? "TIMEOUT" : invalidJSON ? "NON_JSON" : http ? "HTTP_"+http : "NO_RESPONSE";
    // Pure validation errors have no bearing on network access.
    if (!external && scope !== "SUPPORT" && [400,404,409,422].includes(http) && !invalidJSON) return;
    const entry = {scope, code, http, external, write, at: Date.now(), ms: Math.max(0, Date.now()-started)};
    if (scope === "SUPPORT") return entry;
    const last = history.at(-1);
    if (last && last.code === code && last.scope === scope && last.write === write && last.http === http && last.external === external) {
      entry.count = (last.count || 1) + 1;
      history.pop();
    }
    history.push(entry);
    if (history.length > 5) history.shift();
  }
  function describe(e) {
    const {scope,code,http,external,write,at,ms} = e;
    const head = external ? "RCSB PDB" : text("브라우저 → 분석 서버","Browser → analysis server");
    const reason = Object.hasOwn(localReasons, code) ? text(...localReasons[code])
      : code === "HTTP_407" ? text("프록시 인증이 필요합니다. 관리자에게 문의하세요.","Proxy authentication required. Contact IT.")
      : code === "PROXY" ? text("프록시 연결 실패. 프록시 설정을 확인하세요.","Proxy connection failed. Check proxy settings.")
      : code === "INVALID_RESPONSE" ? text("응답이 비었거나 손상됐습니다. 다시 받으세요.","The response was empty or damaged. Download again.")
      : code === "DNS" ? text("서버 이름 조회 실패. DNS 설정을 확인하세요.","Name lookup failed. Check DNS.")
      : code === "TLS_EXPIRED" ? text("인증서 만료. 서버 시각과 갱신 여부를 확인하세요.","Certificate expired. Check clock and renewal.")
      : code === "TLS_NOT_YET_VALID" ? text("인증서 유효기간 전입니다. 서버 시각을 확인하세요.","Certificate not yet valid. Check clock.")
      : code === "TLS_HOSTNAME" ? text("인증서의 서버 이름 불일치","Certificate hostname mismatch")
      : code === "TLS_ISSUER" ? text("인증서 발급자를 확인할 수 없습니다.","Could not verify the certificate issuer.")
      : code === "TLS_CERT" ? text("인증서 검증 실패. 서버 시각과 사내 인증서를 확인하세요.","Certificate check failed. Check clock and corporate certificates.")
      : code === "TLS" ? text("TLS 보안 연결 실패","TLS negotiation failed")
      : code === "HTTP_401" ? text("로그인을 확인하세요.","Check sign-in.")
      : code === "HTTP_403" ? text("접근이 거부됐습니다. 권한과 접근 정책을 확인하세요.","Access denied. Check permissions and access policy.")
      : code === "HTTP_429" ? text("요청 횟수가 제한됐습니다.","Rate limit reached.")
      : code === "HTTP_404" && external ? text("PDB 번호와 조립체 번호를 확인하세요.","Check PDB and assembly identifiers.")
      : code === "HTTP_404" ? text("진단 경로나 작업을 찾지 못했습니다.","Diagnostic endpoint or job not found.")
      : code === "UNEXPECTED_HTML" ? text("요청한 자료 대신 웹페이지가 왔습니다. 로그인 안내나 접근 제한 페이지인지 확인하세요.","A web page arrived instead of the requested data. Check for a sign-in or access page.")
      : code === "NON_JSON" ? text("예상과 다른 응답입니다. 로그인·중계 화면을 확인하세요.","Unexpected response. Check for a sign-in or gateway page.")
      : code === "TIMEOUT" ? text("응답 시간 초과. 지연 원인은 확인되지 않았습니다.","Response timed out. Cause unknown.")
      : code === "NO_RESPONSE" ? text("응답 없음. 서버 실행 상태와 연결을 확인하세요.","No response. Check the server and connection.")
      : code === "RESET" ? text("연결이 끊겼습니다.","Connection interrupted.")
      : code === "NO_ROUTE" ? text("연결 경로가 없습니다.","Network unreachable.")
      : code === "REFUSED" ? text("연결이 거부됐습니다.","Connection refused.")
      : text("서버 또는 중계 응답 오류","Server or gateway error");
    const uncertain = write && !external && ["TIMEOUT","NON_JSON","NO_RESPONSE"].includes(code);
    const area = {SUPPORT:"진단 조회", API:"화면 요청", ENV:"환경 확인", JOBS:write?"작업 요청":"작업 조회", INPUT:"입력", INSTALL:"설치", RECEIPT:"접수 확인"}[scope];
    return head+" · "+text(area,scope)+" · "+code+" · "+ms+" ms"+(http && !code.startsWith("HTTP_") ? " · HTTP "+http : "")
      +" · "+new Date(at).toISOString()+(e.count ? " ×"+e.count : "")+"\n"+reason+
      (uncertain ? text(" 접수 여부를 작업·로그에서 먼저 확인하세요."," Check Jobs before submitting again.") : "");
  }

  let revision = 0;
  async function show(job) {
    const modal = document.getElementById("support-dialog");
    const output = document.getElementById("support-text");
    const save = document.getElementById("support-save");
    const mine = ++revision;
    save.disabled = true;
    output.textContent = text("기록을 확인하고 있습니다.","Reading records…");
    if (!modal.open) modal.showModal();
    const recent = history.filter(item => Date.now()-item.at < 30*60*1000).slice().reverse();
    let summary;
    try {
      const params = new URLSearchParams({lang: I18N.language});
      if (job) params.set("job",job);
      const result = await api("/api/support?"+params, undefined, {timeoutMs:5000});
      summary = result.summary;
    } catch (err) {
      summary = err.supportEntry ? describe(err.supportEntry) : text("서버 기록을 읽지 못했습니다.","Server records unavailable.");
    }
    if (mine !== revision || !modal.open) return;
    if (recent.length) {
      summary += "\n\n"+text("이 탭의 최근 오류 · 30분 이내 · 다른 작업 포함","Recent errors in this tab · 30 min · across jobs")+"\n"+recent.map(describe).join("\n");
    }
    output.textContent = summary;
    save.disabled = false;
    save.onclick = () => saveBlob(new Blob([summary+"\n"], {type:"text/plain;charset=utf-8"}),
      "NanoCoFold_support_"+new Date().toISOString().replace(/[-:.]/g, "")+".txt");
  }
  return {observe, show};
})();

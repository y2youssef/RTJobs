/**
 * RTJobs: Indeed sign-in code relay (Google Apps Script web app).
 *
 * Runs inside the owner's Gmail on Google's servers, so the scraper never holds
 * a mail password. The scraper POSTs {"secret": "...", "since": <epoch ms>} and
 * gets back ONLY the 6-digit code of the newest genuine Indeed email received
 * after `since`:
 *   {"ok": true, "code": "123456", "received": 1765000000000}
 *   {"ok": true, "code": null}     nothing yet (the scraper asks again)
 *   {"ok": false}                  bad request or wrong secret (no detail, on purpose)
 *
 * Safety rules (INDEED.md "Automatic sign-in code"):
 * - read-only Gmail access (appsscript.json oauthScopes); only the code leaves Google;
 * - only mail Gmail itself authenticated as indeed.com (DMARC pass in the TOP
 *   Authentication-Results header, the one Gmail adds; a forged copy further
 *   down the message is ignored);
 * - only mail received after `since` (minus CLOCK_SKEW_MS) and at most MAX_AGE_MS old;
 * - the secret lives in Script Properties (RELAY_SECRET), never in this file;
 * - nothing is logged in doPost (no secret, no code).
 *
 * Setup: paste this file + appsscript.json into a new project at script.google.com,
 * run setup() once (asks for read-only Gmail access, prints the secret to the
 * execution log), then Deploy > New deployment > Web app.
 */

// Indeed's sign-in mail (seen 2026-12-06): From "Indeed <login@indeed.com>",
// Subject "Sign in to Indeed with code: 123456", body "Your Indeed code is 123456."
const SENDER = 'login@indeed.com';
const SENDER_QUERY = 'from:' + SENDER + ' newer_than:1h';  // then the DMARC check
const SUBJECT_RE = /^\s*Sign in to Indeed with code:\s*(\d{6})\s*$/i;
const BODY_RE = /Your Indeed code is\s*(\d{6})\b/i;
const ALLOWED_DOMAINS = ['indeed.com'];             // and their subdomains
const MAX_AGE_MS = 15 * 60 * 1000;
const CLOCK_SKEW_MS = 2 * 60 * 1000;                // the PC's clock vs Google's
const SECRET_KEY = 'RELAY_SECRET';

function doPost(e) {
  let body;
  try {
    body = JSON.parse(e.postData.contents);
  } catch (err) {
    return reply_({ok: false});
  }
  const secret = PropertiesService.getScriptProperties().getProperty(SECRET_KEY);
  if (!secret || secret.length < 32 || !safeEqual_(String(body.secret || ''), secret)) {
    return reply_({ok: false});
  }
  const since = Math.max((Number(body.since) || 0) - CLOCK_SKEW_MS, Date.now() - MAX_AGE_MS);
  const found = findCode_(since);
  return reply_(found ? {ok: true, code: found.code, received: found.received}
                      : {ok: true, code: null});
}

function doGet() {
  return reply_({ok: false});  // POST only: a secret in a URL ends up in logs
}

/** Newest genuine Indeed code received after `sinceMs`, or null. */
function findCode_(sinceMs) {
  const list = Gmail.Users.Messages.list('me', {q: SENDER_QUERY, maxResults: 10, includeSpamTrash: true});
  for (const ref of (list.messages || [])) {  // newest first
    const msg = Gmail.Users.Messages.get('me', ref.id, {format: 'full'});
    const received = Number(msg.internalDate);
    if (!(received >= sinceMs)) continue;
    const headers = msg.payload.headers || [];
    if (!isGenuine_(headers) || !fromSender_(headers)) continue;
    const code = extractCode_(header_(headers, 'Subject'), bodyText_(msg.payload));
    if (code) return {code: code, received: received};
  }
  return null;
}

/** DMARC passed for an allowed domain, judged by the TOP Authentication-Results
 * header only (Gmail prepends its own; anything below came with the message). */
function isGenuine_(headers) {
  const auth = headers.filter(h => h.name.toLowerCase() === 'authentication-results');
  if (!auth.length) return false;
  const top = auth[0].value;
  if (!/^\s*mx\.google\.com\s*;/i.test(top)) return false;
  const m = top.match(/\bdmarc=pass\b[^;]*?\bheader\.from=([A-Za-z0-9.-]+)/i);
  if (!m) return false;
  const domain = m[1].toLowerCase();
  return ALLOWED_DOMAINS.some(d => domain === d || domain.endsWith('.' + d));
}

/** The 6-digit code from Indeed's exact sign-in wording only (subject first,
 * then body). Any other Indeed mail (job alerts with salaries...) yields null. */
function extractCode_(subject, text) {
  const m = (subject || '').match(SUBJECT_RE) || (text || '').match(BODY_RE);
  return m ? m[1] : null;
}

/** The From address is exactly SENDER (the DMARC check already proved the domain). */
function fromSender_(headers) {
  const m = header_(headers, 'From').match(/<([^>]+)>\s*$/);
  const addr = (m ? m[1] : header_(headers, 'From')).trim().toLowerCase();
  return addr === SENDER;
}

function bodyText_(payload) {
  const plain = [], html = [];
  (function walk(part) {
    if (!part) return;
    const data = part.body && part.body.data;
    if (data && part.mimeType === 'text/plain') plain.push(decode_(data));
    if (data && part.mimeType === 'text/html') html.push(decode_(data));
    (part.parts || []).forEach(walk);
  })(payload);
  if (plain.length) return plain.join('\n');
  return html.join('\n')
    .replace(/<(style|script)[\s\S]*?<\/\1>/gi, ' ')
    .replace(/<[^>]+>/g, ' ')
    .replace(/&nbsp;/g, ' ')
    .replace(/\s+/g, ' ');
}

/** Body data arrives as bytes from the advanced Gmail service, or as base64url
 * (padding optional) elsewhere. An unreadable part is skipped, never fatal. */
function decode_(data) {
  try {
    if (typeof data !== 'string') return Utilities.newBlob(data).getDataAsString('UTF-8');
    let s = data.replace(/-/g, '+').replace(/_/g, '/');
    while (s.length % 4) s += '=';
    return Utilities.newBlob(Utilities.base64Decode(s)).getDataAsString('UTF-8');
  } catch (err) {
    return '';
  }
}

function header_(headers, name) {
  const h = headers.find(x => x.name.toLowerCase() === name.toLowerCase());
  return h ? h.value : '';
}

function safeEqual_(a, b) {
  let diff = a.length ^ b.length;
  for (let i = 0; i < Math.max(a.length, b.length); i++) {
    diff |= (a.charCodeAt(i) || 0) ^ (b.charCodeAt(i) || 0);
  }
  return diff === 0;
}

function reply_(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(ContentService.MimeType.JSON);
}

/** Run once in the editor: creates the secret if missing and prints it.
 * Copy it into the production .env as INDEED_CODE_RELAY_SECRET. */
function setup() {
  const props = PropertiesService.getScriptProperties();
  let secret = props.getProperty(SECRET_KEY);
  if (!secret) {
    secret = (Utilities.getUuid() + Utilities.getUuid()).replace(/-/g, '');
    props.setProperty(SECRET_KEY, secret);
  }
  Logger.log('INDEED_CODE_RELAY_SECRET=' + secret);
  Gmail.Users.Messages.list('me', {q: SENDER_QUERY, maxResults: 1});  // proves Gmail access works
  Logger.log('Gmail access OK. Next: Deploy > New deployment > Web app.');
}

/** Run in the editor to check the newest Indeed emails WITHOUT exposing codes:
 * every digit is shown as # and email addresses as <email>. Safe to copy the log into a chat. */
function debugLatest() {
  const list = Gmail.Users.Messages.list('me', {q: 'from:' + SENDER + ' newer_than:90d', maxResults: 3, includeSpamTrash: true});
  if (!(list.messages || []).length) Logger.log('No Indeed sign-in email in the last 90 days.');
  for (const ref of (list.messages || [])) {
    try {
      logOne_(Gmail.Users.Messages.get('me', ref.id, {format: 'full'}));
    } catch (err) {
      Logger.log('Could not read message: ' + err);
    }
  }
}

function logOne_(msg) {
  const headers = msg.payload.headers || [];
  const mask = s => String(s || '').replace(/[\w.+-]+@[\w-]+(\.[\w-]+)+/g, '<email>').replace(/\d/g, '#');
  const auth = headers.filter(h => h.name.toLowerCase() === 'authentication-results').map(h => h.value);
  Logger.log([
    'received: ' + new Date(Number(msg.internalDate)).toISOString(),
    'from: ' + header_(headers, 'From'),
    'subject: ' + mask(header_(headers, 'Subject')),
    'genuine (DMARC + sender): ' + (isGenuine_(headers) && fromSender_(headers)),
    'code found: ' + (extractCode_(header_(headers, 'Subject'), bodyText_(msg.payload)) ? 'yes' : 'NO'),
    'top auth header: ' + mask(auth[0] || 'none').slice(0, 300),
    'body: ' + mask(bodyText_(msg.payload)).slice(0, 1200),
  ].join('\n'));
}

// Blocks any browser call that would enter an email or US phone number that is not the candidate's (2026-12-22).
// On 2026-11-21 the robot submitted an invented email and phone. OpenCode loads this file through "plugin" in
// opencode-live.json / opencode-shadow.json. The live config DENIES pw_*; only the config hook below unlocks it,
// so a missing or broken plugin, or an unreadable policy, leaves the robot with no browser at all.
// Export exactly one thing: OpenCode treats every exported function as a plugin.
import { readFileSync } from 'node:fs'

const POLICY = '/home/clawd/jobhunter/job-hunter/scripts/external_policy.json'
const SEP = '[\\s.\\-()/]*'
const PHONE = new RegExp(`(?<!\\w)(?:\\+|00)?(?:1${SEP})?\\(?\\d{3}${SEP}\\d{3}${SEP}\\d{4}(?!\\d)`, 'g')
const EMAIL = /([\w.+%-]*)@((?:[\w-]+\.)+[a-z][\w-]*)/gi
const URLS = /https?:\/\/[^\s'"`]+|\b(?:[\w-]+\.)+[a-z]{2,}\/[^\s'"`]*/gi
const WRITES = new RegExp([
  '(?:fill|type|press|pressSequentially|insertText|setRangeText|setAttribute|execCommand|selectOption|setInputFiles|assign|call|apply|defineProperty|sendBeacon|fetch|eval|Function|open|send|append|set)\\s*\\(',
  'keyboard|clipboard|Reflect|XMLHttpRequest|DataTransfer',
  '\\.(?:value|innerText|textContent|innerHTML)\\s*\\+?=(?!=)',
  '\\[[^\\]]*\\]\\s*(?:\\(|=(?!=))',
].join('|'))
const HIDDEN = /atob|fromCharCode|fromCodePoint|unescape\s*\(|decodeURI|(['"`])@\1/

const block = (why) => { throw new Error(`CONTACT GUARD blocked this call: ${why}. Use only contact.email and contact.phone from scripts/external_policy.json. Nothing was entered.`) }
const clean = (s) => String(s).normalize('NFKC').replace(/[\u200b-\u200d\u2060\ufeff\u00ad]/g, '').replace(/[\u2010-\u2015\u2212]/g, '-')
const national = (s) => s.replace(/\D/g, '').replace(/^(?:00)?1(?=\d{10}$)/, '')

function contact(path) {
  let c
  try { c = JSON.parse(readFileSync(path, 'utf8')).contact } catch { block('the policy file cannot be read') }
  const email = String(c?.email ?? '').trim().toLowerCase(), phone = national(String(c?.phone ?? ''))
  if (!/^[^\s@]+@[^\s@]+\.[a-z]+$/.test(email) || phone.length !== 10) block('the policy has no valid contact email and phone')
  return { email, phone }
}

function scan(raw, me) {
  const text = clean(raw)
  for (const m of text.matchAll(EMAIL)) {
    if (!m[1] && text[m.index - 1] === '/') continue // https://medium.com/@name.surname
    if (m[0].toLowerCase() !== me.email) block('an email address that is not his')
  }
  for (const m of text.replace(URLS, ' ').matchAll(PHONE)) if (national(m[0]) !== me.phone) block('a phone number that is not his')
}

function field(label, value, me) {
  const text = clean(value ?? '')
  scan(text, me)
  // A field labelled as a phone also catches 7-digit, split and foreign numbers.
  const digits = text.replace(/\D/g, '')
  if (/\b(?:tele)?phone\b|\bmobile\b|\bcell\b/i.test(label) && !/\bext/i.test(label) && /^[\d\s()+.\-/]+$/.test(text)
      && digits.length > 2 && !('1' + me.phone).includes(digits)) block('a phone number that is not his')
}

function code(raw, me) {
  let text = clean(raw).replace(/\\u\{?([\da-f]{4,6})\}?|\\x([\da-f]{2})/gi, (_, u, x) => String.fromCodePoint(parseInt(u ?? x, 16)))
  if (!WRITES.test(text)) return // only reads the page
  if (HIDDEN.test(text)) block('page-writing code that assembles or decodes text; use pw_browser_type or pw_browser_fill_form')
  text = text.replace(/['"`]\s*\+\s*['"`]/g, '').replace(/['"`]\s*\+\s*(?=\d)|(?<=\d)\s*\+\s*['"`]/g, '')
  scan(text.replace(/\[[\w-]+[*^$|~]?=\s*\\?["']?[^\]"']*\\?["']?\]/g, ' ')         // [id="4012345678"]
    .replace(/\b\w*(?:id|token)["']?\s*[:=]\s*["'`]?\d+/gi, ' '), me)               // jobId = 5456407008
}

export const ContactGuard = async (_input, options = {}) => {
  const path = options.policy ?? POLICY
  let digitKeys = 0
  return {
    config: async (cfg) => {
      if (!options.unlock) return
      contact(path)
      cfg.permission['pw_*'] = 'allow'
    },
    'tool.execute.before': async ({ tool }, { args }) => {
      if (!tool.startsWith('pw_')) return
      const name = tool.replace(/^pw_(?:browser_)?/, ''), a = args ?? {}
      const enters = /fill|type|run_code|evaluate|press|select|drop|dialog/.test(name)
      if (!enters) {
        if (/^\s*(?:javascript|data):/i.test(a.url ?? '')) block('a script address')
        if (!/snapshot|screenshot|wait/.test(name)) digitKeys = 0
        return
      }
      const me = contact(path)
      const label = `${a.element ?? ''} ${a.target ?? ''}`
      if (/press/.test(name)) {
        const key = clean(a.key ?? '')
        if (key.length > 1) scan(key, me)
        digitKeys = /^\d$/.test(key) ? digitKeys + 1 : digitKeys
        if (key === '@' || digitKeys > 6) block('contact details typed key by key; use pw_browser_type')
        return
      }
      digitKeys = 0
      if (/run_code|evaluate/.test(name)) {
        if (/run_code/.test(name) && a.filename) block('code loaded from a file cannot be checked')
        const source = a.code ?? a.function
        if (typeof source !== 'string') block('code that cannot be checked')
        return code(source, me)
      }
      if (/fill/.test(name)) {
        if (!Array.isArray(a.fields)) block('form fields that cannot be checked')
        for (const f of a.fields) field(`${f.name ?? ''} ${f.element ?? ''} ${f.target ?? ''}`, f.value, me)
        return
      }
      for (const v of [a.text, a.promptText, ...[a.values ?? []].flat(), ...Object.values(a.data ?? {})]) if (v != null) field(label, v, me)
    },
  }
}

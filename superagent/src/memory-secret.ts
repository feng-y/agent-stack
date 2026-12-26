const SECRET_SHAPE = /\b(?:(?:gh[pousr]_|github_pat_|glpat-|sk-|xox[abprs]-|xapp-|tvly-|AIza)[\w-]{8,}|(?:AKIA|ASIA)[A-Z0-9]{16}\b|eyJ[\w-]{5,}\.[\w-]{8,}\.[\w-]{8,})|-----BEGIN (?:[A-Z0-9]+ ){0,4}PRIVATE KEY-----/;
const SECRET_LABEL = /(?:^| )(?:password|passwd|pwd|passcode|api ?key|access ?key(?: id)?|private ?key|secret(?: ?key)?|token|client ?secret|cookie|authorization|credentials?)$/i;
const CHINESE_LABEL = /(?:密码|口令|令牌|密钥|私钥|凭证)$/u;
const LABELLED_VALUE = /((?<![\w-])[A-Za-z][\w-]*(?:[ \t]+(?:api[ \t]+key|key(?:[ \t]+id)?|secret|token))?|密码|口令|令牌|密钥|私钥|凭证)["'`]?[ \t]*(?:([:=：＝])|\bis\b|[为是][ \t]*[：:]?)[ \t]*/giu;
const HTTP_CREDENTIAL = /\b(?:bearer|authorization["']?[ \t]*:[ \t]*["']?basic)[ \t]+([\w.+/~=-]+)/gi;
const URL_TEXT = /(?<![a-z0-9+.-])[a-z][a-z0-9+.-]*:\/\/[^\s<>"'`]+/gi;
const REFERENCE = /^(?:\$(?:\{[^}]+\}|[A-Za-z_]\w*$)|<|%\w+%$|\{\{|(?:process\.)?env(?:\.|\[)|os\.environ|(?:os\.)?getenv\(|secrets(?:\.|\[))/i;
const PLACEHOLDER = /^(?:\[redacted\]|\*{3,}|…|\.{3})$/i;
const RULE_START = /^(?:a|an|the|not|in|use|set|read|store|never|keep|provide|load|configure|rotate|stored|managed|required|do|must|should|no)\b|^(?:不要|请从|从环境|使用|必须|仅|用来|用于|已过期|不能|不应)/iu;

function secretLabel(name: string): boolean {
  return SECRET_LABEL.test(name.replace(/([a-z0-9])([A-Z])/g, '$1 $2').replace(/[_\s.-]+/g, ' ')) || CHINESE_LABEL.test(name);
}

function suppliedValue(value: string): boolean {
  return value !== '' && !REFERENCE.test(value) && !PLACEHOLDER.test(value);
}

export function containsMemorySecret(text: string): boolean {
  if (SECRET_SHAPE.test(text)) return true;
  for (const [, value] of text.matchAll(HTTP_CREDENTIAL)) {
    if (value && !/^(?:authentication|authorization|credentials?|tokens?|scheme|auth)[.]?$/i.test(value) && suppliedValue(value)) return true;
  }
  for (const [urlText] of text.matchAll(URL_TEXT)) {
    const url = URL.parse(urlText);
    if (!url) continue;
    if (suppliedValue(url.password)) return true;
    for (const [name, value] of url.searchParams) {
      if ((secretLabel(name) || /^(?:key|auth|sig|signature)$/i.test(name)) && suppliedValue(value)) return true;
    }
  }
  for (const match of text.matchAll(LABELLED_VALUE)) {
    const [assignment = '', name = '', delimiter] = match;
    if (!secretLabel(name)) continue;
    const offset = match.index + assignment.length;
    const valuePattern = /(\$\{[^}\r\n]+\}|(?:process\.)?env\[[^\]\r\n]+\]|(?:os\.)?getenv\(|os\.environ\[[^\]\r\n]+\]|\{\{[^}\r\n]+\}\})|"([^"\r\n]*)"|'([^'\r\n]*)'|`([^`\r\n]*)`|([^\s"'`<>{}()[\],;]+)/y;
    valuePattern.lastIndex = offset;
    const value = valuePattern.exec(text);
    if (!value || value[1]) continue;
    const literal = value[2] ?? value[3] ?? value[4] ?? value[5] ?? '';
    if (!suppliedValue(literal)) continue;
    if (/authorization$/i.test(name) && /^(basic|bearer)$/i.test(literal)) continue;
    if (value[5] && !delimiter && /^(?:required|mandatory|optional|invalid|incorrect|expired|必填项?|必填的|可选的?|无效的?)[.!?。！？]?$/i.test(literal)) continue;
    // shortcut: prose can resemble an assignment, extend these checks when real false positives appear.
    if (value[5] && delimiter !== '=' && delimiter !== '＝' && RULE_START.test(literal) &&
        (/^\p{Script=Han}/u.test(literal) || /[ \t]/.test(text[valuePattern.lastIndex] ?? ''))) continue;
    return true;
  }
  return false;
}

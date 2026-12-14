// Mirrors the backend whitelist (contract/utils/clause_html.py): bold, italic,
// underline, line breaks and http/https/mailto links. Everything else is text.
const ALLOWED_TAGS = new Set(['B', 'STRONG', 'I', 'EM', 'U', 'A', 'BR']);
const DROP_TAGS = new Set(['SCRIPT', 'STYLE']);
const ALLOWED_SCHEMES = ['http:', 'https:', 'mailto:'];

const escapeHtml = (text: string) =>
  text.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');

const escapeAttr = (text: string) => escapeHtml(text).replace(/"/g, '&quot;');

const renderNode = (node: Node): string => {
  if (node.nodeType === Node.TEXT_NODE) return escapeHtml(node.textContent || '');
  if (node.nodeType !== Node.ELEMENT_NODE) return '';
  const el = node as Element;
  if (DROP_TAGS.has(el.tagName)) return '';
  const inner = Array.from(el.childNodes).map(renderNode).join('');
  if (!ALLOWED_TAGS.has(el.tagName)) return inner;
  const tag = el.tagName.toLowerCase();
  if (tag === 'br') return '<br>';
  if (tag === 'a') {
    const href = (el.getAttribute('href') || '').replace(/\s+/g, '');
    let valid = false;
    try {
      valid = ALLOWED_SCHEMES.includes(new URL(href).protocol);
    } catch {
      valid = false;
    }
    if (!valid) return inner;
    return `<a href="${escapeAttr(href)}" target="_blank" rel="noopener noreferrer">${inner}</a>`;
  }
  return `<${tag}>${inner}</${tag}>`;
};

export const clauseToHtml = (value: string): string => {
  if (!value || typeof DOMParser === 'undefined') return '';
  const doc = new DOMParser().parseFromString(value, 'text/html');
  return Array.from(doc.body.childNodes).map(renderNode).join('');
};

// Text a reader would see (no tags, no link URLs), with whitespace collapsed.
export const clauseToText = (value: string): string => {
  if (!value) return '';
  if (typeof DOMParser === 'undefined') {
    return value.replace(/<[^>]*>/g, ' ').replace(/\s+/g, ' ').trim();
  }
  const doc = new DOMParser().parseFromString(clauseToHtml(value), 'text/html');
  return (doc.body.textContent || '').replace(/\s+/g, ' ').trim();
};

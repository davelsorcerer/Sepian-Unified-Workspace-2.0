(() => {
  'use strict';

  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

  const editor = $('#editor');
  const sidePanel = $('#sidePanel');
  const STORAGE_KEY = 'homowrite.doc.v1';
  const THEME_KEY = 'homowrite.theme';

  const PAGE_SIZES = { letter: [8.5, 11], a4: [8.27, 11.69], legal: [8.5, 14], a5: [5.83, 8.27] };
  const DEFAULT_LAYOUT = { size: 'letter', orientation: 'portrait', margin: 1, lineHeight: 1.15, paraGap: 10, zoom: 100 };

  const state = {
    title: 'Untitled document',
    layout: { ...DEFAULT_LAYOUT },
    spellcheck: true,
    theme: 'light'
  };

  const MISSPELLINGS = {
    teh: 'the', adn: 'and', recieve: 'receive', definately: 'definitely', seperate: 'separate',
    occured: 'occurred', untill: 'until', becuase: 'because', wich: 'which', thier: 'their',
    freind: 'friend', accomodate: 'accommodate', tommorow: 'tomorrow', neccessary: 'necessary',
    enviroment: 'environment', wierd: 'weird', truely: 'truly', arguement: 'argument',
    calender: 'calendar', concious: 'conscious', embarass: 'embarrass', existance: 'existence',
    goverment: 'government', independant: 'independent', occassion: 'occasion',
    recomend: 'recommend', refered: 'referred', succesful: 'successful', tendancy: 'tendency',
    writting: 'writing', alot: 'a lot'
  };

  const TOGGLE_CMDS = [
    'bold', 'italic', 'underline', 'strikeThrough',
    'justifyLeft', 'justifyCenter', 'justifyRight', 'justifyFull',
    'insertUnorderedList', 'insertOrderedList', 'subscript', 'superscript'
  ];

  const findState = { cursor: null, lastQuery: '' };
  let savedRange = null;
  let saveTimer = null;
  let recheckTimer = null;
  let hasChecked = false;
  let currentIssues = [];

  /* ---------- Small helpers ---------- */

  function escapeHtml(value) {
    return String(value).replace(/[&<>"']/g, (c) => (
      { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
    ));
  }

  function escapeRegex(value) {
    return value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  }

  function plainText() {
    return editor.innerText.replace(/\u00a0/g, ' ');
  }

  function toast(message) {
    const el = $('#toast');
    el.textContent = message;
    el.classList.add('show');
    clearTimeout(toast.timer);
    toast.timer = setTimeout(() => el.classList.remove('show'), 2600);
  }

  function sanitizeHtml(html) {
    const tpl = document.createElement('template');
    tpl.innerHTML = html;
    tpl.content.querySelectorAll('script,style,iframe,object,embed,link,meta,form').forEach((el) => el.remove());
    tpl.content.querySelectorAll('*').forEach((el) => {
      Array.from(el.attributes).forEach((attr) => {
        const name = attr.name.toLowerCase();
        if (name.startsWith('on')) el.removeAttribute(attr.name);
        else if ((name === 'href' || name === 'src') && /^\s*javascript:/i.test(attr.value)) el.removeAttribute(attr.name);
      });
    });
    return tpl.innerHTML;
  }

  function textToHtml(text) {
    const blocks = text.replace(/\r\n?/g, '\n').split(/\n{2,}/);
    return blocks.map((block) => '<p>' + escapeHtml(block).replace(/\n/g, '<br>') + '</p>').join('');
  }

  /* ---------- Selection helpers ---------- */

  document.addEventListener('selectionchange', () => {
    const sel = window.getSelection();
    if (!sel || !sel.rangeCount) return;
    const range = sel.getRangeAt(0);
    if (editor.contains(range.commonAncestorContainer)) {
      savedRange = range.cloneRange();
      updateToolbar();
    }
  });

  function restoreSelection() {
    editor.focus({ preventScroll: true });
    if (savedRange && editor.contains(savedRange.startContainer) && editor.contains(savedRange.endContainer)) {
      const sel = window.getSelection();
      sel.removeAllRanges();
      sel.addRange(savedRange);
    } else {
      savedRange = null;
    }
  }

  function placeCaretAtEnd() {
    const range = document.createRange();
    range.selectNodeContents(editor);
    range.collapse(false);
    const sel = window.getSelection();
    sel.removeAllRanges();
    sel.addRange(range);
    savedRange = range.cloneRange();
  }

  function selectText(node, start, end) {
    const range = document.createRange();
    range.setStart(node, start);
    range.setEnd(node, end);
    const sel = window.getSelection();
    sel.removeAllRanges();
    sel.addRange(range);
    savedRange = range.cloneRange();
    const block = node.parentElement && node.parentElement.closest('p, li, h1, h2, h3, blockquote, pre, td, th, div');
    if (block && block.scrollIntoView) block.scrollIntoView({ block: 'center', behavior: 'smooth' });
  }

  /* ---------- Formatting commands ---------- */

  function exec(cmd, value = null) {
    restoreSelection();
    try { document.execCommand('styleWithCSS', false, true); } catch (err) { /* ignore */ }
    document.execCommand(cmd, false, value);
    editor.focus({ preventScroll: true });
    onDocChange();
    updateToolbar();
  }

  function setFontSize(ptValue) {
    restoreSelection();
    try { document.execCommand('styleWithCSS', false, false); } catch (err) { /* ignore */ }
    document.execCommand('fontSize', false, '7');
    editor.querySelectorAll('font[size="7"]').forEach((font) => {
      font.querySelectorAll('[style*="font-size"]').forEach((el) => { el.style.fontSize = ''; });
      const span = document.createElement('span');
      span.style.fontSize = ptValue;
      while (font.firstChild) span.appendChild(font.firstChild);
      font.replaceWith(span);
    });
    try { document.execCommand('styleWithCSS', false, true); } catch (err) { /* ignore */ }
    editor.focus({ preventScroll: true });
    onDocChange();
    updateToolbar();
  }

  function setBlock(tag) {
    restoreSelection();
    try {
      if (!document.execCommand('formatBlock', false, '<' + tag + '>')) {
        document.execCommand('formatBlock', false, tag);
      }
    } catch (err) { /* ignore */ }
    editor.focus({ preventScroll: true });
    onDocChange();
    updateToolbar();
  }

  function clearFormat() {
    restoreSelection();
    document.execCommand('removeFormat', false);
    document.execCommand('unlink', false);
    editor.focus({ preventScroll: true });
    onDocChange();
    updateToolbar();
  }

  function insertHtml(html) {
    restoreSelection();
    document.execCommand('insertHTML', false, html);
    editor.focus({ preventScroll: true });
    onDocChange();
    updateToolbar();
  }

  function updateToolbar() {
    const sel = window.getSelection();
    if (!sel || !sel.rangeCount) return;
    const range = sel.getRangeAt(0);
    if (!editor.contains(range.commonAncestorContainer)) return;

    for (const btn of $$('.rbtn[data-cmd]')) {
      const cmd = btn.dataset.cmd;
      if (!TOGGLE_CMDS.includes(cmd)) continue;
      let on = false;
      try { on = document.queryCommandState(cmd); } catch (err) { on = false; }
      btn.classList.toggle('active', on);
      btn.setAttribute('aria-pressed', on ? 'true' : 'false');
    }

    let node = range.startContainer;
    const el = node.nodeType === 1 ? node : node.parentElement;
    if (!el) return;
    const cs = getComputedStyle(el);

    const family = (cs.fontFamily.split(',')[0] || '').replace(/["']/g, '').trim().toLowerCase();
    const familySelect = $('#fontFamily');
    const familyOpt = Array.from(familySelect.options).find((o) => o.value.toLowerCase() === family);
    if (familyOpt) familySelect.value = familyOpt.value;

    const pt = Math.round(parseFloat(cs.fontSize) * 0.75);
    const sizeSelect = $('#fontSize');
    const sizeVal = pt + 'pt';
    if (Array.from(sizeSelect.options).some((o) => o.value === sizeVal)) sizeSelect.value = sizeVal;

    const block = el.closest('h1,h2,h3,blockquote,pre,p,li');
    const blockSelect = $('#blockFormat');
    if (block && editor.contains(block)) {
      const tag = block.tagName.toLowerCase();
      const map = { h1: 'h1', h2: 'h2', h3: 'h3', blockquote: 'blockquote', pre: 'pre', p: 'p', li: 'p' };
      if (map[tag]) blockSelect.value = map[tag];
    }
  }
  /* ---------- Persistence and status ---------- */

  function onDocChange() {
    updateStats();
    setSaveState('dirty');
    clearTimeout(saveTimer);
    saveTimer = setTimeout(saveDoc, 650);
  }

  function serialize() {
    return {
      version: 1,
      title: state.title,
      html: editor.innerHTML,
      layout: state.layout,
      spellcheck: state.spellcheck,
      when: Date.now()
    };
  }

  function saveDoc() {
    clearTimeout(saveTimer);
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(serialize()));
      setSaveState('saved');
    } catch (err) {
      setSaveState('error');
    }
  }

  function setSaveState(kind) {
    const el = $('#saveState');
    el.classList.remove('saved', 'dirty', 'error');
    if (kind === 'saved') { el.textContent = 'Saved'; el.classList.add('saved'); }
    else if (kind === 'dirty') { el.textContent = 'Saving…'; el.classList.add('dirty'); }
    else { el.textContent = 'Not saved: too large for browser storage'; el.classList.add('error'); }
  }

  function loadDoc() {
    try {
      const raw = localStorage.getItem(STORAGE_KEY);
      if (!raw) return;
      const data = JSON.parse(raw);
      if (!data || typeof data !== 'object') return;
      state.title = typeof data.title === 'string' && data.title ? data.title : 'Untitled document';
      state.layout = { ...DEFAULT_LAYOUT, ...(data.layout || {}) };
      state.spellcheck = data.spellcheck !== false;
      if (typeof data.html === 'string') editor.innerHTML = sanitizeHtml(data.html);
    } catch (err) {
      /* ignore broken saved data */
    }
  }

  function updateStats() {
    const text = plainText();
    const words = (text.match(/[\p{L}\p{N}][\p{L}\p{N}'’\-]*/gu) || []).length;
    const chars = text.length;
    let sentences = (text.match(/[^.!?\n]+[.!?]+/g) || []).length;
    if (!sentences && words) sentences = 1;
    const read = words ? Math.max(1, Math.round(words / 200)) : 0;

    $('#statWords').textContent = words + (words === 1 ? ' word' : ' words');
    $('#statChars').textContent = chars + (chars === 1 ? ' character' : ' characters');
    $('#statRead').textContent = read ? read + ' min read' : '0 min read';
    $('#sWords').textContent = words;
    $('#sChars').textContent = chars;
    $('#sSentences').textContent = sentences;
    $('#sRead').textContent = read ? read + ' min' : '—';
  }

  /* ---------- Layout ---------- */

  function paperDims() {
    const pair = PAGE_SIZES[state.layout.size] || PAGE_SIZES.letter;
    const landscape = state.layout.orientation === 'landscape';
    return { w: landscape ? pair[1] : pair[0], h: landscape ? pair[0] : pair[1] };
  }

  function applyLayout() {
    const { w, h } = paperDims();
    const root = document.documentElement;
    const L = state.layout;
    root.style.setProperty('--paper-w', w + 'in');
    root.style.setProperty('--paper-h', h + 'in');
    root.style.setProperty('--margin', L.margin + 'in');
    root.style.setProperty('--doc-line-height', String(L.lineHeight));
    root.style.setProperty('--doc-para-gap', L.paraGap + 'px');
    root.style.setProperty('--zoom', String((L.zoom || 100) / 100));
    $('#printStyle').textContent = '@page { size: ' + w + 'in ' + h + 'in; margin: ' + L.margin + 'in; }';
    $('#pageSize').value = L.size;
    $('#orientation').value = L.orientation;
    $('#margin').value = String(L.margin);
    $('#lineSpacing').value = String(L.lineHeight);
    $('#paraSpacing').value = String(L.paraGap);
    $('#zoomSelect').value = String(L.zoom);
  }

  /* ---------- Theme ---------- */

  function setTheme(theme) {
    state.theme = theme;
    document.documentElement.dataset.theme = theme;
    try { localStorage.setItem(THEME_KEY, theme); } catch (err) { /* ignore */ }
  }

  function loadTheme() {
    let theme = '';
    try { theme = localStorage.getItem(THEME_KEY) || ''; } catch (err) { /* ignore */ }
    if (theme !== 'dark' && theme !== 'light') {
      theme = window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
    }
    setTheme(theme);
  }

  /* ---------- Spell check ---------- */

  function applySpellcheck() {
    editor.setAttribute('spellcheck', state.spellcheck ? 'true' : 'false');
    const btn = $('#btnSpell');
    btn.classList.toggle('active', state.spellcheck);
    btn.setAttribute('aria-pressed', state.spellcheck ? 'true' : 'false');
    $('#spellLabel').textContent = state.spellcheck ? 'Spell check: On' : 'Spell check: Off';
  }

  /* ---------- Find and replace ---------- */

  function textNodes() {
    const walker = document.createTreeWalker(editor, NodeFilter.SHOW_TEXT, {
      acceptNode(node) {
        if (!node.nodeValue) return NodeFilter.FILTER_REJECT;
        const parent = node.parentElement;
        if (parent && parent.closest('.page-break')) return NodeFilter.FILTER_REJECT;
        return NodeFilter.FILTER_ACCEPT;
      }
    });
    const nodes = [];
    let node;
    while ((node = walker.nextNode())) nodes.push(node);
    return nodes;
  }

  function buildPattern(find, options = {}) {
    const { matchCase = false, wholeWord = false } = options;
    let pattern = escapeRegex(find).replace(/ /g, '[ \\u00a0]');
    if (wholeWord) pattern = '\\b' + pattern + '\\b';
    return new RegExp(pattern, matchCase ? 'g' : 'gi');
  }

  function smartCase(replacement, matched) {
    if (/^[a-z]/.test(replacement) && /^[A-Z]/.test(matched)) {
      return replacement[0].toUpperCase() + replacement.slice(1);
    }
    return replacement;
  }

  function replaceInEditor(find, replace, options = {}) {
    const { matchCase = false, wholeWord = false, all = true, smart = false, occurrence = 0 } = options;
    if (!find) return 0;
    let count = 0;
    let skipped = 0;
    for (const node of textNodes()) {
      if (!all && count >= 1) break;
      const value = node.nodeValue;
      const re = buildPattern(find, { matchCase, wholeWord });
      if (!re.test(value)) continue;
      re.lastIndex = 0;
      let remaining = all ? Infinity : 1 - count;
      const next = value.replace(re, (m) => {
        if (skipped < occurrence) { skipped++; return m; }
        if (remaining <= 0) return m;
        remaining--;
        count++;
        return smart ? smartCase(replace, m) : replace;
      });
      if (next !== value) node.nodeValue = next;
    }
    return count;
  }

  function openFind() {
    $('#findBar').classList.remove('hidden');
    const sel = window.getSelection();
    let prefill = '';
    if (sel && sel.rangeCount && !sel.isCollapsed) {
      const range = sel.getRangeAt(0);
      if (editor.contains(range.commonAncestorContainer)) {
        prefill = sel.toString();
        if (prefill.length > 80 || /\n/.test(prefill)) prefill = '';
      }
    }
    const input = $('#findInput');
    if (prefill) input.value = prefill;
    input.focus();
    input.select();
  }

  function closeFind() {
    $('#findBar').classList.add('hidden');
    findState.cursor = null;
    findState.lastQuery = '';
    editor.focus({ preventScroll: true });
  }

  function findNext() {
    const query = $('#findInput').value;
    if (!query) { $('#findInput').focus(); return false; }
    const matchCase = $('#matchCase').checked;
    const re = buildPattern(query, { matchCase });
    const nodes = textNodes();
    if (!nodes.length) { toast('No matches'); return false; }
    const sig = query + (matchCase ? '|C' : '|I');
    let startNode = findState.cursor && findState.lastQuery === sig ? findState.cursor.node : null;
    let startOffset = startNode ? findState.cursor.offset : 0;
    let startIndex = startNode ? nodes.indexOf(startNode) : -1;
    if (startIndex < 0) { startNode = null; startOffset = 0; startIndex = 0; }

    const tryNodes = (from, endExclusive, nodeStart, offset) => {
      for (let i = from; i < endExclusive; i++) {
        const node = nodes[i];
        re.lastIndex = node === nodeStart ? offset : 0;
        const m = re.exec(node.nodeValue);
        if (m) {
          selectText(node, m.index, m.index + m[0].length);
          findState.cursor = { node, offset: m.index + m[0].length };
          findState.lastQuery = sig;
          return true;
        }
      }
      return false;
    };

    if (startNode) {
      if (tryNodes(startIndex, nodes.length, startNode, startOffset)) return true;
      if (tryNodes(0, startIndex + 1, null, 0)) return true;
    } else if (tryNodes(0, nodes.length, null, 0)) {
      return true;
    }
    toast('No matches for “' + query + '”');
    return false;
  }

  function replaceCurrent() {
    const query = $('#findInput').value;
    if (!query) { $('#findInput').focus(); return; }
    const replaceText = $('#replaceInput').value;
    const matchCase = $('#matchCase').checked;
    const sel = window.getSelection();
    const inEditor = sel && sel.rangeCount && !sel.isCollapsed && editor.contains(sel.getRangeAt(0).commonAncestorContainer);
    if (inEditor) {
      const selected = sel.toString();
      const same = matchCase ? selected === query : selected.toLowerCase() === query.toLowerCase();
      if (same) {
        restoreSelection();
        document.execCommand('insertText', false, replaceText);
        findState.cursor = null;
        onDocChange();
        updateToolbar();
      }
    }
    findNext();
  }

  function replaceAll() {
    const query = $('#findInput').value;
    const replaceText = $('#replaceInput').value;
    if (!query) { $('#findInput').focus(); return; }
    const count = replaceInEditor(query, replaceText, { matchCase: $('#matchCase').checked, all: true });
    findState.cursor = null;
    if (count) {
      onDocChange();
      toast('Replaced ' + count + (count === 1 ? ' match' : ' matches'));
    } else {
      toast('No matches found');
    }
  }
  /* ---------- Grammar and spelling check ---------- */

  function collectIssues(text) {
    const found = [];
    const seen = new Set();
    const add = (index, matched, replacement, message, kind, wholeWord = true) => {
      if (!matched || index < 0) return;
      const key = index + ':' + matched.length;
      if (seen.has(key)) return;
      seen.add(key);
      found.push({
        id: key, index, length: matched.length, find: matched,
        replace: replacement, message, kind, wholeWord
      });
    };
    const run = (re, handler) => {
      re.lastIndex = 0;
      let m;
      while ((m = re.exec(text)) !== null) {
        if (m[0].length === 0) { re.lastIndex++; continue; }
        handler(m);
      }
    };

    // Repeated words
    run(/\b([A-Za-z][A-Za-z'’-]*)[ \t\u00a0]+\1\b/gi, (m) => {
      add(m.index, m[0], m[1], 'Repeated word: “' + m[1] + '”. Keep only one.', 'grammar', true);
    });

    // More than one space between words
    run(/(?<=\S)[ \u00a0]{2,}(?=\S)/g, (m) => {
      add(m.index, m[0], ' ', 'Use only one space between words.', 'grammar', false);
    });

    // Space before punctuation
    run(/[ \u00a0]+([,.;:!?])/g, (m) => {
      add(m.index, m[0], m[1], 'Remove the space before “' + m[1] + '”.', 'grammar', false);
    });

    // Missing space after punctuation
    run(/(?<!\d)([.;:!?])([A-Za-z])/g, (m) => {
      if (m[1] === '.' && /[a-z]/.test(m[2])) return;
      add(m.index, m[0], m[1] + ' ' + m[2], 'Add a space after “' + m[1] + '”.', 'grammar', false);
    });

    // Sentence starts with a lowercase letter
    run(/(^|[.!?]["”')\]]?[ \t\u00a0]+)([a-z])/gm, (m) => {
      const idx = m.index + m[1].length;
      const wordMatch = /^[a-z]+/.exec(text.slice(idx));
      if (!wordMatch) return;
      const word = wordMatch[0];
      add(idx, word, word[0].toUpperCase() + word.slice(1), 'Start the sentence with a capital letter.', 'grammar', true);
    });

    // Lowercase i
    run(/\bi\b/g, (m) => {
      if (text[m.index + 1] === '.') return;
      add(m.index, 'i', 'I', 'Write “I” as a capital letter.', 'grammar', true);
    });

    // a / an
    run(/\b(a|an)[ \t\u00a0]+([A-Za-z][A-Za-z'’-]*)/gi, (m) => {
      const article = m[1].toLowerCase();
      const word = m[2];
      if (/^[A-Z]{2,}/.test(word)) return;
      const lower = word.toLowerCase();
      const vowel = /^[aeiou]/.test(lower);
      if (article === 'a' && vowel) {
        if (/^(uni|use|usu|uti|eu|one|once|ubiq|uk|ewe)/.test(lower)) return;
        add(m.index, m[0], 'an ' + word, 'Use “an” before “' + word + '”.', 'grammar', true);
      } else if (article === 'an' && !vowel) {
        if (/^(hour|honest|honor|honour|heir|herb)/.test(lower)) return;
        add(m.index, m[0], 'a ' + word, 'Use “a” before “' + word + '”.', 'grammar', true);
      }
    });

    // could of / would of ...
    run(/\b(could|would|should|must|might)[ \t\u00a0]+of\b/gi, (m) => {
      add(m.index, m[0], m[1] + ' have', 'Use “' + m[1] + ' have” instead of “' + m[0] + '”.', 'grammar', true);
    });

    // your welcome
    run(/\byour[ \t\u00a0]+welcome\b/gi, (m) => {
      add(m.index, m[0], "you're welcome", 'Use “you\'re welcome”.', 'grammar', true);
    });

    // their is / are / was / were
    run(/\btheir[ \t\u00a0]+(is|are|was|were|will|would)\b/gi, (m) => {
      add(m.index, m[0], 'there ' + m[1], 'Use “there ' + m[1] + '”.', 'grammar', true);
    });

    // Common misspellings
    for (const [wrong, right] of Object.entries(MISSPELLINGS)) {
      run(new RegExp('\\b' + wrong + '\\b', 'gi'), (m) => {
        add(m.index, m[0], right, 'Possible misspelling: “' + m[0] + '” → “' + right + '”.', 'spelling', true);
      });
    }

    // Double punctuation
    run(/([!?])\1+/g, (m) => {
      add(m.index, m[0], m[1], 'Use one “' + m[1] + '”.', 'grammar', false);
    });

    found.sort((a, b) => a.index - b.index);
    return found.slice(0, 200);
  }

  function clearIssueList(message) {
    currentIssues = [];
    $('#issueList').textContent = '';
    $('#btnFixAll').classList.add('hidden');
    $('#checkHint').textContent = message || 'Click “Check grammar” to look for common mistakes.';
  }

  function openSide() {
    sidePanel.classList.remove('hidden');
  }

  function closeSide() {
    sidePanel.classList.add('hidden');
  }

  function applyIssueFix(issue) {
    // Find which occurrence of the text this issue points at.
    const text = plainText();
    const re = buildPattern(issue.find, { matchCase: false, wholeWord: issue.wholeWord });
    let occurrence = 0;
    let m;
    re.lastIndex = 0;
    while ((m = re.exec(text)) !== null) {
      if (m.index >= issue.index) break;
      occurrence++;
      if (m[0].length === 0) re.lastIndex++;
    }
    return replaceInEditor(issue.find, issue.replace, {
      matchCase: false, wholeWord: issue.wholeWord, all: false, smart: true, occurrence
    });
  }

  function renderIssues() {
    const list = $('#issueList');
    list.textContent = '';
    const text = plainText();
    $('#btnFixAll').classList.toggle('hidden', currentIssues.length === 0);

    if (!currentIssues.length) {
      const empty = document.createElement('li');
      empty.className = 'issue-empty';
      empty.textContent = 'No common grammar or spelling problems found.';
      list.appendChild(empty);
      $('#checkHint').textContent = 'Browser spell check also marks misspelled words while you type.';
      return;
    }

    $('#checkHint').textContent = currentIssues.length + ' suggestion' + (currentIssues.length === 1 ? '' : 's') + ' found. Click Fix to apply one, or Ignore.';

    for (const issue of currentIssues) {
      const li = document.createElement('li');
      li.className = 'issue';

      const top = document.createElement('div');
      top.className = 'issue-top';
      const badge = document.createElement('span');
      badge.className = 'badge ' + issue.kind;
      badge.textContent = issue.kind === 'spelling' ? 'Spelling' : 'Grammar';
      const msg = document.createElement('span');
      msg.className = 'issue-msg';
      msg.textContent = issue.message;
      top.append(badge, msg);

      const example = document.createElement('div');
      example.className = 'issue-example';
      const before = text.slice(Math.max(0, issue.index - 24), issue.index);
      const after = text.slice(issue.index + issue.length, issue.index + issue.length + 24);
      example.appendChild(document.createTextNode((issue.index > 24 ? '…' : '') + before));
      const mark = document.createElement('mark');
      mark.textContent = text.slice(issue.index, issue.index + issue.length);
      example.appendChild(mark);
      const tail = after + (issue.index + issue.length + 24 < text.length ? '…' : '');
      example.appendChild(document.createTextNode(tail));

      const actions = document.createElement('div');
      actions.className = 'issue-actions';
      const fixBtn = document.createElement('button');
      fixBtn.type = 'button';
      fixBtn.className = 'small primary';
      fixBtn.textContent = 'Fix';
      const ignoreBtn = document.createElement('button');
      ignoreBtn.type = 'button';
      ignoreBtn.className = 'small ghost';
      ignoreBtn.textContent = 'Ignore';

      fixBtn.addEventListener('click', () => {
        const fixed = applyIssueFix(issue);
        if (fixed) onDocChange();
        checkGrammar(false);
      });
      ignoreBtn.addEventListener('click', () => {
        currentIssues = currentIssues.filter((x) => x !== issue);
        renderIssues();
      });

      actions.append(fixBtn, ignoreBtn);
      li.append(top, example, actions);
      list.appendChild(li);
    }
  }

  function checkGrammar() {
    openSide();
    currentIssues = collectIssues(plainText());
    renderIssues();
    updateStats();
    return currentIssues;
  }

  function fixAll() {
    let fixed = 0;
    for (const issue of [...currentIssues]) {
      fixed += applyIssueFix(issue);
    }
    if (fixed) onDocChange();
    checkGrammar();
    toast(fixed ? 'Applied ' + fixed + ' fix' + (fixed === 1 ? '' : 'es') : 'Nothing could be fixed automatically. Edit the text by hand.');
  }
  /* ---------- Insert tools ---------- */

  function insertTable() {
    const rows = Math.min(20, Math.max(1, parseInt($('#tblRows').value, 10) || 3));
    const cols = Math.min(12, Math.max(1, parseInt($('#tblCols').value, 10) || 3));
    $('#tblRows').value = rows;
    $('#tblCols').value = cols;
    let html = '<table><thead><tr>';
    for (let c = 1; c <= cols; c++) html += '<th>Header ' + c + '</th>';
    html += '</tr></thead><tbody>';
    for (let r = 0; r < rows; r++) html += '<tr>' + '<td><br></td>'.repeat(cols) + '</tr>';
    html += '</tbody></table><p><br></p>';
    insertHtml(html);
    toast('Table added: ' + rows + ' × ' + cols);
  }

  function insertLink() {
    const sel = window.getSelection();
    const hasText = sel && sel.rangeCount && !sel.isCollapsed && editor.contains(sel.getRangeAt(0).commonAncestorContainer);
    const url = prompt('Link address (for example https://example.com):', 'https://');
    if (!url || !url.trim()) return;
    let href = url.trim();
    if (!/^(https?:|mailto:|tel:)/i.test(href)) href = 'https://' + href;
    if (hasText) {
      restoreSelection();
      document.execCommand('createLink', false, href);
      editor.focus({ preventScroll: true });
      onDocChange();
      updateToolbar();
    } else {
      const label = prompt('Text to show for the link:', href.replace(/^https?:\/\//, '')) || href;
      insertHtml('<a href="' + escapeHtml(href) + '">' + escapeHtml(label) + '</a>');
    }
  }

  function insertDate() {
    const text = new Date().toLocaleDateString(undefined, { year: 'numeric', month: 'long', day: 'numeric' });
    restoreSelection();
    document.execCommand('insertText', false, text);
    editor.focus({ preventScroll: true });
    onDocChange();
  }

  function fileToDataUrl(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onerror = () => reject(reader.error);
      reader.onload = () => {
        if (file.type === 'image/svg+xml' || file.type === 'image/gif') { resolve(reader.result); return; }
        const img = new Image();
        img.onerror = () => resolve(reader.result);
        img.onload = () => {
          const MAX = 1400;
          if (img.width <= MAX && file.size < 400 * 1024) { resolve(reader.result); return; }
          const scale = Math.min(1, MAX / img.width);
          const canvas = document.createElement('canvas');
          canvas.width = Math.max(1, Math.round(img.width * scale));
          canvas.height = Math.max(1, Math.round(img.height * scale));
          const ctx = canvas.getContext('2d');
          ctx.fillStyle = '#ffffff';
          ctx.fillRect(0, 0, canvas.width, canvas.height);
          ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
          resolve(canvas.toDataURL('image/jpeg', 0.85));
        };
        img.src = reader.result;
      };
      reader.readAsDataURL(file);
    });
  }

  async function insertImageFile(event) {
    const file = event.target.files && event.target.files[0];
    if (!file) return;
    try {
      const src = await fileToDataUrl(file);
      insertHtml('<img src="' + src + '" alt="' + escapeHtml(file.name) + '">');
      toast('Image inserted');
    } catch (err) {
      toast('Could not read the image.');
    }
    event.target.value = '';
  }

  async function pastePlain() {
    let text = '';
    try {
      text = await navigator.clipboard.readText();
    } catch (err) {
      toast('The browser blocked clipboard access. Press Ctrl+V to paste.');
      return;
    }
    if (!text) { toast('The clipboard is empty.'); return; }
    restoreSelection();
    document.execCommand('insertText', false, text);
    editor.focus({ preventScroll: true });
    onDocChange();
  }

  /* ---------- Templates ---------- */

  function buildTemplates() {
    const strip = $('#templateStrip');
    const templates = window.HOMOWRITE_TEMPLATES || [];
    for (const tpl of templates) {
      const card = document.createElement('button');
      card.type = 'button';
      card.className = 'tpl-card';
      card.title = 'Use the ' + tpl.name + ' template';

      const thumb = document.createElement('span');
      thumb.className = 'tpl-thumb';
      thumb.style.setProperty('--tpl-accent', tpl.accent || '#49a8ff');
      for (const cls of ['w80', 'w60', 'w70', 'w40']) {
        const line = document.createElement('span');
        line.className = 'tpl-line ' + cls;
        thumb.appendChild(line);
      }
      const name = document.createElement('span');
      name.className = 'tpl-name';
      name.textContent = tpl.name;
      const desc = document.createElement('span');
      desc.className = 'tpl-desc';
      desc.textContent = tpl.desc;

      card.append(thumb, name, desc);
      card.addEventListener('click', () => applyTemplate(tpl));
      strip.appendChild(card);
    }
  }

  function applyTemplate(tpl) {
    const hasContent = plainText().trim().length > 0;
    if (hasContent && !confirm('Replace the current document with the “' + tpl.name + '” template?')) return;
    editor.innerHTML = sanitizeHtml(tpl.html || '');
    savedRange = null;
    if (!state.title || state.title === 'Untitled document') {
      state.title = tpl.id === 'blank' ? 'Untitled document' : tpl.name;
      $('#docTitle').value = state.title;
    }
    clearIssueList('Click “Check grammar” to look for common mistakes.');
    hasChecked = false;
    editor.focus();
    placeCaretAtEnd();
    onDocChange();
    toast('Template loaded: ' + tpl.name);
  }

  /* ---------- New, open, save, export ---------- */

  function newDoc() {
    const hasContent = plainText().trim().length > 0;
    if (hasContent && !confirm('Start a new document? The current text will be cleared.')) return;
    editor.innerHTML = '';
    savedRange = null;
    state.title = 'Untitled document';
    $('#docTitle').value = state.title;
    clearIssueList();
    hasChecked = false;
    editor.focus();
    onDocChange();
  }

  async function openFile(event) {
    const file = event.target.files && event.target.files[0];
    if (!file) return;
    try {
      const text = await file.text();
      let html;
      if (/\.html?$/i.test(file.name)) {
        const doc = new DOMParser().parseFromString(text, 'text/html');
        const inner = doc.querySelector('#editor');
        html = inner ? inner.innerHTML : (doc.body ? doc.body.innerHTML : '');
        html = sanitizeHtml(html);
      } else {
        html = textToHtml(text);
      }
      editor.innerHTML = html;
      savedRange = null;
      state.title = file.name.replace(/\.[^.]+$/, '') || 'Untitled document';
      $('#docTitle').value = state.title;
      clearIssueList();
      hasChecked = false;
      onDocChange();
      editor.focus();
      toast('Opened ' + file.name);
    } catch (err) {
      toast('Could not open that file.');
    }
    event.target.value = '';
  }

  function safeFileName(name) {
    const cleaned = (name || 'Untitled document')
      .replace(/[\\/:*?"<>|]+/g, '-')
      .replace(/\s+/g, ' ')
      .trim();
    return cleaned || 'Untitled document';
  }

  function downloadFile(name, content, type) {
    // HoMo Write on the phone: the Android app saves the file to Downloads.
    const nativeSave = window.SepianSave;
    if (nativeSave && typeof nativeSave.save === 'function') {
      try {
        const bytes = new TextEncoder().encode(String(content));
        let binary = '';
        for (let i = 0; i < bytes.length; i += 0x8000) {
          binary += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
        }
        nativeSave.save(String(name || 'document'), String(type || 'text/plain'), btoa(binary));
        return;
      } catch (err) {
        /* fall back to the browser download */
      }
    }
    const blob = new Blob([content], { type });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = name;
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1500);
  }

  function contentCss(forWord) {
    const L = state.layout;
    return [
      'body { margin: 0; color: #1a1d24; background: #fff; font-family: Arial, Helvetica, sans-serif; font-size: 12pt; line-height: ' + L.lineHeight + '; }',
      'p { margin: 0 0 ' + L.paraGap + 'px; }',
      'h1 { font-size: 24pt; line-height: 1.2; margin: 0 0 12px; }',
      'h2 { font-size: 17pt; line-height: 1.25; margin: 18px 0 8px; }',
      'h3 { font-size: 14pt; line-height: 1.3; margin: 14px 0 6px; }',
      'blockquote { margin: 0 0 ' + L.paraGap + 'px; padding-left: 14px; border-left: 3px solid #8fb4e8; color: #3d4a5f; }',
      'pre { margin: 0 0 ' + L.paraGap + 'px; padding: 10px 12px; border-radius: 6px; background: #f1f4f9; font-family: Consolas, "Courier New", monospace; font-size: 10.5pt; white-space: pre-wrap; }',
      'ul, ol { margin: 0 0 ' + L.paraGap + 'px; padding-left: 26px; }',
      'li { margin-bottom: 2px; }',
      'a { color: #1665d8; }',
      'img { max-width: 100%; height: auto; }',
      'table { border-collapse: collapse; width: 100%; margin: 6px 0 ' + L.paraGap + 'px; }',
      'th, td { border: 1px solid #9aa7b8; padding: 6px 8px; vertical-align: top; text-align: left; }',
      'th { background: #eef2f8; font-weight: 700; }',
      'hr { border: none; border-top: 1px solid #b8c2d0; margin: 16px 0; }',
      '.page-break { height: 0; margin: 26px 0; border-top: 2px dashed #9bb7e0; break-after: page; page-break-after: always; }'
    ].join('\n');
  }

  function docToStandaloneHtml() {
    const { w, h } = paperDims();
    const L = state.layout;
    return '<!DOCTYPE html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n' +
      '<meta name="viewport" content="width=device-width, initial-scale=1">\n' +
      '<title>' + escapeHtml(state.title) + '</title>\n<style>\n' +
      contentCss() + '\n' +
      '@media screen { body { background: #e9edf4; } .page { box-sizing: border-box; width: ' + w + 'in; min-height: ' + h + 'in; margin: 24px auto; padding: ' + L.margin + 'in; background: #fff; box-shadow: 0 10px 30px rgba(16,30,54,.15); } }\n' +
      '@media print { .page { width: auto; min-height: 0; margin: 0; padding: 0; box-shadow: none; } ' +
      '@page { size: ' + w + 'in ' + h + 'in; margin: ' + L.margin + 'in; } ' +
      '.page-break { border: none !important; margin: 0 !important; } th { -webkit-print-color-adjust: exact; print-color-adjust: exact; } }\n' +
      '</style>\n</head>\n<body>\n<div class="page">\n' + editor.innerHTML + '\n</div>\n</body>\n</html>\n';
  }

  function saveFile() {
    saveDoc();
    downloadFile(safeFileName(state.title) + '.html', docToStandaloneHtml(), 'text/html');
    toast('Saved HTML file');
  }

  function exportDoc() {
    const { w, h } = paperDims();
    const L = state.layout;
    const html = '<html xmlns:o="urn:schemas-microsoft-com:office:office" xmlns:w="urn:schemas-microsoft-com:office:word" xmlns="http://www.w3.org/TR/REC-html40">' +
      '<head><meta charset="utf-8"><title>' + escapeHtml(state.title) + '</title>' +
      '<!--[if gte mso 9]><xml><w:WordDocument><w:View>Print</w:View></w:WordDocument></xml><![endif]-->' +
      '<style>@page { size: ' + w + 'in ' + h + 'in; margin: ' + L.margin + 'in; } ' + contentCss() + '</style>' +
      '</head><body>' + editor.innerHTML + '</body></html>';
    downloadFile(safeFileName(state.title) + '.doc', html, 'application/msword');
    toast('Exported Word document');
  }
  /* ---------- Wiring ---------- */

  function setTab(name) {
    $$('.tab').forEach((tab) => {
      const on = tab.dataset.tab === name;
      tab.classList.toggle('active', on);
      tab.setAttribute('aria-selected', on ? 'true' : 'false');
    });
    $$('.ribbon-panel').forEach((panel) => panel.classList.toggle('active', panel.dataset.panel === name));
  }

  function bind() {
    const ribbon = $('.ribbon');
    ribbon.addEventListener('mousedown', (e) => {
      if (e.target.closest('button')) e.preventDefault();
    });
    ribbon.addEventListener('click', (e) => {
      const btn = e.target.closest('button[data-cmd]');
      if (btn) exec(btn.dataset.cmd);
    });

    $$('.tab').forEach((tab) => tab.addEventListener('click', () => setTab(tab.dataset.tab)));

    // Top bar
    $('#btnNew').addEventListener('click', newDoc);
    $('#btnOpen').addEventListener('click', () => $('#fileOpen').click());
    $('#btnSave').addEventListener('click', saveFile);
    $('#btnExportDoc').addEventListener('click', exportDoc);
    $('#btnPrint').addEventListener('click', () => window.print());
    $('#btnTheme').addEventListener('click', () => setTheme(state.theme === 'dark' ? 'light' : 'dark'));

    // Title
    $('#docTitle').addEventListener('input', (e) => {
      state.title = e.target.value.trim() || 'Untitled document';
      onDocChange();
    });
    $('#docTitle').addEventListener('keydown', (e) => {
      if (e.key === 'Enter') { e.preventDefault(); editor.focus(); }
    });

    // Font controls
    $('#fontFamily').addEventListener('change', (e) => { if (e.target.value) exec('fontName', e.target.value); });
    $('#fontSize').addEventListener('change', (e) => { if (e.target.value) setFontSize(e.target.value); });
    $('#foreColor').addEventListener('input', (e) => { $('#foreSwatch').style.background = e.target.value; });
    $('#foreColor').addEventListener('change', (e) => { $('#foreSwatch').style.background = e.target.value; exec('foreColor', e.target.value); });
    $('#hiliteColor').addEventListener('input', (e) => { $('#hiliteSwatch').style.background = e.target.value; });
    $('#hiliteColor').addEventListener('change', (e) => { $('#hiliteSwatch').style.background = e.target.value; exec('hiliteColor', e.target.value); });
    $('#btnClearFormat').addEventListener('click', clearFormat);
    $('#blockFormat').addEventListener('change', (e) => { if (e.target.value) setBlock(e.target.value); });
    $('#btnPaste').addEventListener('click', pastePlain);

    // Insert
    $('#btnInsertTable').addEventListener('click', insertTable);
    $('#btnInsertImage').addEventListener('click', () => $('#fileImage').click());
    $('#btnInsertLink').addEventListener('click', insertLink);
    $('#btnInsertDate').addEventListener('click', insertDate);
    $('#btnInsertBreak').addEventListener('click', () => insertHtml('<div class="page-break" contenteditable="false"></div><p><br></p>'));
    $('#btnInsertHr').addEventListener('click', () => exec('insertHorizontalRule'));
    $('#symbolSelect').addEventListener('change', (e) => {
      const value = e.target.value;
      if (value) insertHtml(escapeHtml(value));
      e.target.value = '';
    });

    // Layout
    $('#pageSize').addEventListener('change', (e) => { state.layout.size = e.target.value; applyLayout(); onDocChange(); });
    $('#orientation').addEventListener('change', (e) => { state.layout.orientation = e.target.value; applyLayout(); onDocChange(); });
    $('#margin').addEventListener('change', (e) => { state.layout.margin = parseFloat(e.target.value) || 1; applyLayout(); onDocChange(); });
    $('#lineSpacing').addEventListener('change', (e) => { state.layout.lineHeight = parseFloat(e.target.value) || 1.15; applyLayout(); onDocChange(); });
    $('#paraSpacing').addEventListener('change', (e) => { state.layout.paraGap = parseFloat(e.target.value) || 0; applyLayout(); onDocChange(); });
    $('#zoomSelect').addEventListener('change', (e) => { state.layout.zoom = parseInt(e.target.value, 10) || 100; applyLayout(); saveDoc(); });

    // Review
    $('#btnSpell').addEventListener('click', () => {
      state.spellcheck = !state.spellcheck;
      applySpellcheck();
      saveDoc();
      toast(state.spellcheck ? 'Spell check on' : 'Spell check off');
    });
    $('#btnGrammar').addEventListener('click', () => {
      hasChecked = true;
      const issues = checkGrammar();
      toast(issues.length ? issues.length + ' suggestion' + (issues.length === 1 ? '' : 's') + ' found' : 'No common problems found');
    });
    $('#btnStats').addEventListener('click', () => { openSide(); updateStats(); });
    $('#btnFind').addEventListener('click', openFind);
    $('#btnCloseSide').addEventListener('click', closeSide);
    $('#btnFixAll').addEventListener('click', fixAll);

    // Find bar
    $('#btnFindNext').addEventListener('click', findNext);
    $('#btnReplace').addEventListener('click', replaceCurrent);
    $('#btnReplaceAll').addEventListener('click', replaceAll);
    $('#btnFindClose').addEventListener('click', closeFind);
    $('#findInput').addEventListener('keydown', (e) => {
      if (e.key === 'Enter') { e.preventDefault(); findNext(); }
    });
    $('#findInput').addEventListener('input', () => { findState.cursor = null; findState.lastQuery = ''; });
    $('#replaceInput').addEventListener('keydown', (e) => {
      if (e.key === 'Enter') { e.preventDefault(); replaceCurrent(); }
    });
    $('#matchCase').addEventListener('change', () => { findState.cursor = null; findState.lastQuery = ''; });

    // Editor
    editor.addEventListener('input', () => {
      onDocChange();
      if (!sidePanel.classList.contains('hidden') && hasChecked) {
        clearTimeout(recheckTimer);
        recheckTimer = setTimeout(() => {
          if (!sidePanel.classList.contains('hidden')) checkGrammar();
        }, 900);
      }
    });
    editor.addEventListener('keydown', (e) => {
      if (e.key === 'Tab' && !e.shiftKey && !e.ctrlKey && !e.metaKey && !e.altKey) {
        e.preventDefault();
        document.execCommand('insertText', false, '    ');
        onDocChange();
      }
    });
    editor.addEventListener('blur', () => {
      if (!editor.innerHTML.trim() || editor.innerHTML === '<br>') editor.innerHTML = '';
    });

    // Hidden file inputs
    $('#fileOpen').addEventListener('change', openFile);
    $('#fileImage').addEventListener('change', insertImageFile);

    // Global keys
    document.addEventListener('keydown', (e) => {
      const mod = e.ctrlKey || e.metaKey;
      if (e.key === 'Escape' && !$('#findBar').classList.contains('hidden')) { closeFind(); return; }
      if (!mod || e.altKey) return;
      const key = e.key.toLowerCase();
      if (key === 's') {
        e.preventDefault();
        saveFile();
      } else if (key === 'f' && (document.activeElement === document.body || editor.contains(document.activeElement))) {
        e.preventDefault();
        openFind();
      }
    });
  }

  function init() {
    try { document.execCommand('styleWithCSS', false, true); } catch (err) { /* ignore */ }
    loadTheme();
    loadDoc();
    $('#docTitle').value = state.title;
    buildTemplates();
    bind();
    applyLayout();
    applySpellcheck();
    updateStats();
    setSaveState('saved');
  }

  init();
})();

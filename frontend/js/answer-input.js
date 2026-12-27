// Keep the Latin preedit of a Chinese IME in answer fields only. Chromium's
// insertCompositionText is not cancelable; replace the committed range once,
// never inject an extra character on each Process/229 keydown.
const sessions = new WeakMap();
const han = /\p{Script=Han}/u;

function latin(text) {
  const plain = (text || '').normalize('NFKC');
  if (!/^[a-zA-ZäöüÄÖÜßẞ]+(?:['’ ][a-zA-ZäöüÄÖÜßẞ]+)*$/u.test(plain)) return '';
  // Pinyin IMEs insert syllable boundaries that weren't typed.
  return plain.replace(/['’ ]/g,'');
}

export function inComposition(event) {
  const state = sessions.get(event.target);
  return event.isComposing || event.keyCode === 229 || !!state?.range ||
         ((event.key === 'Enter' || event.code === 'NumpadEnter') && !!state?.confirming);
}

export function answerReady(inputs, showToast, reveal=false) {
  for (const input of inputs) {
    const state = sessions.get(input);
    if (!state) continue;
    // A form's implicit submit can follow an IME keydown even when the
    // answer handler did not call requestSubmit(). Never grade that event.
    if (state.range || state.confirming) return false;
    if (!reveal && han.test(input.value)) {
      input.focus();
      input.select();
      showToast('检测到汉字，本次未提交。请重新输入，组词时按 Enter 保留字母，或切到英文输入。');
      return false;
    }
  }
  return true;
}

export function bindAnswerInput(input, lang) {
  if (!['en','de'].includes(lang)) return;
  if (input.closest('.cloze-sentence') && document.getElementById('cue-form')) {
    input.setAttribute('aria-describedby', 'cue-form');
  }
  input.lang = lang;
  input.autocapitalize = 'off';
  input.setAttribute('autocorrect','off');
  const state = {range:null, confirming:null};
  sessions.set(input,state);

  input.addEventListener('compositionstart', () => {
    const start = input.selectionStart, end = input.selectionEnd;
    state.range = {left:input.value.slice(0,start), right:input.value.slice(end), raw:''};
  });
  function remember(event) {
    const range = state.range;
    if (!range || event.data == null) return;
    if (!han.test(event.data || '')) range.raw = latin(event.data);
  }
  input.addEventListener('compositionupdate', remember);
  for (const type of ['beforeinput','input']) {
    input.addEventListener(type, event => {
      if (event.inputType==='insertCompositionText') remember(event);
    });
  }
  input.addEventListener('compositionend', event => {
    const range = state.range;
    state.range = null;
    // Some IMEs end composition just before reporting the confirming Enter.
    clearTimeout(state.confirming);
    state.confirming = setTimeout(()=>{ state.confirming=null; },0);
    if (!range || !event.data || !input.isConnected || input.disabled || input.readOnly) return;
    const {left,right,raw} = range;
    const committed = event.data;
    // Never overwrite a partly converted string with a possibly incomplete
    // preedit. Leave it visible for answerReady to flag instead.
    if (han.test(committed) && /\p{Script=Latin}/u.test(committed)) return;
    const replacement = han.test(committed) ? raw : committed.replace(/[Ａ-Ｚａ-ｚ]/g,ch=>ch.normalize('NFKC'));
    if (!replacement || committed===replacement || input.value!==left+committed+right) return;
    input.setRangeText(replacement,left.length,left.length+committed.length,'end');
    input.dispatchEvent(new InputEvent('input',{bubbles:true,inputType:'insertText',data:replacement}));
  });
}

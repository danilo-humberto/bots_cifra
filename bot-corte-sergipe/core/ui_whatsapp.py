"""Abertura do resumo no WhatsApp diretamente pelo navegador do Streamlit."""

import json

import streamlit.components.v1 as components


def renderizar_envio_whatsapp(texto: str) -> None:
    # O telefone fica no navegador. Só montar o link depois da confirmação.
    resumo = json.dumps(texto).replace("<", r"\u003c")
    components.html(_HTML.replace("__RESUMO__", resumo), height=116)


_HTML = r"""
<html lang="pt-BR">
<style>
  body { margin:0; font:14px system-ui,sans-serif; color:#64748b }
  label { display:block; font-weight:600; margin-bottom:6px }
  form { display:flex; gap:8px; margin:0; max-width:540px }
  .campo { display:flex; align-items:center; gap:8px; min-width:0; flex:1;
           border:1px solid #94a3b8; border-radius:8px; padding:0 10px }
  .campo:focus-within { outline:2px solid #15803d; outline-offset:-2px }
  input { font:inherit; min-width:0; width:100%; border:0; background:transparent;
          color:inherit; outline:none; padding:0 }
  input::placeholder { color:inherit; opacity:.8 }
  button { border:0; border-radius:8px; height:40px; background:#15803d;
           color:white; font:600 14px system-ui; padding:0 16px; cursor:pointer }
  button:hover { background:#166534 }
  p { margin:5px 0; font-size:13px }
  .erro { color:#dc2626 }
  @media(prefers-color-scheme:dark) { body { color:#94a3b8 } .erro { color:#f87171 } }
  @media(max-width:370px) { button { padding:0 8px } button span { display:none } }
</style>
<label for="telefone">WhatsApp do destinatário com DDD</label>
<form>
  <div class="campo"><span>+55</span>
    <input id="telefone" type="tel" inputmode="tel" autocomplete="off"
           placeholder="(79) 99999-9999" aria-describedby="aviso">
  </div>
  <button type="submit"><span>Abrir no </span>WhatsApp</button>
</form>
<p id="aviso" role="status">Confira o resumo e confirme o envio no WhatsApp.</p>
<script>
  const campo = document.querySelector('input');
  const aviso = document.querySelector('#aviso');
  const dica = aviso.textContent;
  function informar(erro) {
    aviso.textContent = erro || dica;
    aviso.classList.toggle('erro', Boolean(erro));
    campo.setAttribute('aria-invalid', String(Boolean(erro)));
  }
  function digitos() {
    const valor = campo.value.trim();
    let n = valor.replace(/\D/g, '');
    if (/^\+/.test(valor) || (/^55/.test(valor) && n.length > 11)) {
      if (!n.startsWith('55')) return '';
      n = n.slice(2);
    }
    return n;
  }
  campo.addEventListener('input', () => {
    if (campo.value === '(') campo.value = '';
    const n = digitos();
    if (n.length > 11 || (campo.value && !n) || /[^\d\s()+.-]/.test(campo.value)) {
      informar('Use um telefone brasileiro com DDD.');
      return;
    }
    const pos = campo.value.slice(0, campo.selectionStart).replace(/\D/g, '').length;
    const fim = campo.selectionStart === campo.value.length;
    const corte = n.length === 11 ? 7 : 6;
    campo.value = (n ? '(' + n.slice(0, 2) : '') +
      (n.length > 2 ? ') ' + n.slice(2, corte) : '') +
      (n.length > corte ? '-' + n.slice(corte) : '');
    if (!fim) {
      const cursor = pos + (pos > 0) + 2 * (pos > 2) + (pos > corte);
      campo.setSelectionRange(cursor, cursor);
    }
    informar('');
  });
  document.querySelector('form').addEventListener('submit', event => {
    event.preventDefault();
    const n = digitos();
    if (/[^\d\s()+.-]/.test(campo.value) || !/^[1-9]\d(?:9\d{8}|[2-5]\d{7})$/.test(n)) {
      informar('Confira o DDD e os 8 ou 9 dígitos do telefone.');
      campo.focus();
      return;
    }
    const url = new URL('https://api.whatsapp.com/send');
    url.searchParams.set('phone', '55' + n);
    url.searchParams.set('text', __RESUMO__);
    window.open(url.href, '_blank', 'noopener,noreferrer');
  });
</script>
</html>
"""

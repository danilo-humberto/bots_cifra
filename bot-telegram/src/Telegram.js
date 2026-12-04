/**
 * Telegram.js
 * Camada de comunicacao com a Telegram Bot API via UrlFetchApp.
 */

function _getTelegramBaseUrl() {
  const token = getRequiredProperty('TELEGRAM_BOT_TOKEN');
  return 'https://api.telegram.org/bot' + token;
}

/**
 * Escapa caracteres especiais para uso seguro com parse_mode = "HTML".
 * @param {*} texto
 * @returns {string}
 */
function escaparHtml(texto) {
  if (texto === null || texto === undefined) return '';
  return String(texto)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;');
}

/**
 * Chama um metodo generico da Telegram Bot API via POST JSON.
 * @param {string} metodo
 * @param {Object} payload
 * @returns {Object}
 */
function _chamarTelegramApi(metodo, payload) {
  const url = _getTelegramBaseUrl() + '/' + metodo;
  const opcoes = {
    method: 'post',
    contentType: 'application/json',
    payload: JSON.stringify(payload || {}),
    muteHttpExceptions: true
  };

  const resp = UrlFetchApp.fetch(url, opcoes);
  const status = resp.getResponseCode();
  const corpo = resp.getContentText();

  if (status < 200 || status >= 300) {
    Logger.log('Erro Telegram API (' + metodo + ') HTTP ' + status + ': ' + corpo);
    throw new Error('Falha na Telegram API (' + metodo + '): HTTP ' + status);
  }

  return JSON.parse(corpo);
}

/**
 * Envia uma mensagem de texto (com suporte opcional a botoes inline).
 * @param {number|string} chatId
 * @param {string} textoHtml
 * @param {Object=} replyMarkup
 */
function enviarMensagem(chatId, textoHtml, replyMarkup) {
  const payload = {
    chat_id: chatId,
    text: textoHtml,
    parse_mode: 'HTML'
  };
  if (replyMarkup) {
    payload.reply_markup = replyMarkup;
  }
  return _chamarTelegramApi('sendMessage', payload);
}

/**
 * Edita o texto e/ou botoes de uma mensagem ja enviada.
 * @param {number|string} chatId
 * @param {number} messageId
 * @param {string} textoHtml
 * @param {Object=} replyMarkup
 */
function editarMensagem(chatId, messageId, textoHtml, replyMarkup) {
  const payload = {
    chat_id: chatId,
    message_id: messageId,
    text: textoHtml,
    parse_mode: 'HTML'
  };
  if (replyMarkup) {
    payload.reply_markup = replyMarkup;
  }
  return _chamarTelegramApi('editMessageText', payload);
}

/**
 * Confirma o clique de um botao inline para remover o icone de carregamento no Telegram.
 * @param {string} callbackQueryId
 * @param {string=} texto
 */
function responderCallback(callbackQueryId, texto) {
  const payload = {
    callback_query_id: callbackQueryId
  };
  if (texto) {
    payload.text = texto;
  }
  return _chamarTelegramApi('answerCallbackQuery', payload);
}

/**
 * Baixa um arquivo (foto ou audio) do Telegram pelo file_id e retorna como Blob.
 * @param {string} fileId
 * @returns {GoogleAppsScript.Base.Blob}
 */
function baixarArquivoTelegram(fileId) {
  const info = _chamarTelegramApi('getFile', { file_id: fileId });
  if (!info.ok || !info.result || !info.result.file_path) {
    throw new Error('Nao foi possivel obter file_path do Telegram para file_id: ' + fileId);
  }

  const token = getRequiredProperty('TELEGRAM_BOT_TOKEN');
  const fileUrl = 'https://api.telegram.org/file/bot' + token + '/' + info.result.file_path;
  const resp = UrlFetchApp.fetch(fileUrl, { muteHttpExceptions: true });

  if (resp.getResponseCode() !== 200) {
    throw new Error('Falha ao baixar midia do Telegram: HTTP ' + resp.getResponseCode());
  }

  return resp.getBlob();
}

/**
 * Registra o Webhook do Telegram usando a propriedade WEBAPP_URL das ScriptProperties.
 * Passa drop_pending_updates: true para limpar qualquer fila antiga travada.
 * Execute esta funcao manualmente no editor do Apps Script apos publicar o Web App.
 */
function configurarWebhook() {
  const webAppUrl = getRequiredProperty('WEBAPP_URL');
  const resultado = _chamarTelegramApi('setWebhook', {
    url: webAppUrl,
    allowed_updates: ['message', 'callback_query'],
    drop_pending_updates: true
  });
  Logger.log('Resultado setWebhook: ' + JSON.stringify(resultado));
  return resultado;
}

/**
 * Consulta o status atual do Webhook configurado no Telegram.
 */
function verificarWebhook() {
  const resultado = _chamarTelegramApi('getWebhookInfo', {});
  Logger.log('Resultado getWebhookInfo: ' + JSON.stringify(resultado));
  return resultado;
}

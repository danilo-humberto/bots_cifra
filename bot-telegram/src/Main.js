/**
 * Main.js
 * Ponto de entrada do Web App do Google Apps Script (doGet / doPost).
 * Implementa idempotencia (CacheService), whitelist de tecnicos e o Passo 0 (busca multimodal).
 */

/**
 * Endpoint GET simples para verificar se o Web App esta de pe.
 */
function doGet() {
  return ContentService.createTextOutput(
    JSON.stringify({ status: 'ok', service: 'Bot Movimentacao Ativos TI' })
  ).setMimeType(ContentService.MimeType.JSON);
}

/**
 * Endpoint POST chamado pelo Webhook do Telegram.
 * Usa HtmlService.createHtmlOutput('OK') em vez de ContentService para evitar
 * redirect HTTP 302 Found do Google Apps Script (que o Telegram rejeita no webhook).
 * @param {GoogleAppsScript.Events.DoPost} e
 */
function doPost(e) {
  try {
    if (!e || !e.postData || !e.postData.contents) {
      return HtmlService.createHtmlOutput('OK');
    }

    const update = JSON.parse(e.postData.contents);

    // 1. Idempotencia obrigatoria: ignora update_id ja processado
    if (_jaProcessouUpdate(update.update_id)) {
      Logger.log('Update duplicado ignorado: ' + update.update_id);
      return HtmlService.createHtmlOutput('OK');
    }

    // 2. Roteamento entre callback_query (botoes inline) e message (texto/foto/audio)
    if (update.callback_query) {
      _tratarCallback(update.callback_query);
    } else if (update.message) {
      _tratarMensagem(update.message);
    }
  } catch (erro) {
    Logger.log('Erro nao tratado no doPost: ' + erro.message + '\n' + erro.stack);
  }

  return HtmlService.createHtmlOutput('OK');
}

/**
 * Verifica e registra o update_id no CacheService para garantir idempotencia.
 * @param {number} updateId
 * @returns {boolean} true se ja foi processado
 */
function _jaProcessouUpdate(updateId) {
  if (updateId === null || updateId === undefined) return false;
  const cache = CacheService.getScriptCache();
  const chave = 'tg_upd_' + String(updateId);
  if (cache.get(chave)) {
    return true;
  }
  cache.put(chave, '1', CONFIG.UPDATE_CACHE_TTL_SECONDS);
  return false;
}

/**
 * Salva o estado da conversa do tecnico no CacheService.
 * @param {number|string} userId
 * @param {Object} estado
 */
function _salvarSessao(userId, estado) {
  const cache = CacheService.getScriptCache();
  cache.put('sess_' + String(userId), JSON.stringify(estado), CONFIG.SESSION_TTL_SECONDS);
}

/**
 * Recupera o estado da conversa do tecnico no CacheService.
 * @param {number|string} userId
 * @returns {Object|null}
 */
function _obterSessao(userId) {
  const cache = CacheService.getScriptCache();
  const raw = cache.get('sess_' + String(userId));
  return raw ? JSON.parse(raw) : null;
}

/**
 * Limpa a sessao ativa do tecnico.
 * @param {number|string} userId
 */
function _limparSessao(userId) {
  CacheService.getScriptCache().remove('sess_' + String(userId));
}

/**
 * Trata mensagens recebidas (texto, foto ou audio).
 * @param {Object} message
 */
function _tratarMensagem(message) {
  const chatId = message.chat && message.chat.id;
  const userId = message.from && message.from.id;
  if (!chatId || !userId) return;

  // Whitelist obrigatoria: barra usuarios nao autorizados sem acessar nenhuma planilha
  if (!isUsuarioAutorizado(userId)) {
    enviarMensagem(
      chatId,
      '⛔ <b>Acesso nao autorizado.</b>\n\n' +
        'Seu ID numerico do Telegram e: <code>' + escaparHtml(userId) + '</code>\n' +
        'Envie este numero ao administrador de TI para liberacao na whitelist.'
    );
    return;
  }

  const texto = (message.text || '').trim();

  // Comandos basicos
  if (texto === '/start' || texto === '/ajuda') {
    _limparSessao(userId);
    enviarMensagem(
      chatId,
      '👋 <b>Bot de Movimentacao de Ativos de TI</b>\n\n' +
        'Para consultar ou movimentar um aparelho, envie:\n' +
        '• 📷 <b>Foto</b> da etiqueta de tombamento\n' +
        '• 🎤 <b>Audio</b> ditando o tombamento ou IMEI\n' +
        '• ⌨️ <b>Texto</b> com o tombamento (ex: <code>CMG56 - 0001</code>) ou IMEI\n\n' +
        'Comandos: /lembretes | /cancelar | /meu_id'
    );
    return;
  }

  if (texto === '/meu_id') {
    enviarMensagem(chatId, '🆔 Seu ID do Telegram: <code>' + escaparHtml(userId) + '</code>');
    return;
  }

  if (texto === '/lembretes') {
    const pendentes = listarLembretesPendentesUsuario(userId);
    if (!pendentes.length) {
      enviarMensagem(chatId, '📭 Voce nao possui lembretes pendentes no momento.');
      return;
    }

    const linhas = pendentes.map(function (item, idx) {
      return (idx + 1) + '. <b>' + escaparHtml(item.dataFormatada) + '</b> — ' + escaparHtml(item.mensagem);
    });
    enviarMensagem(chatId, '⏰ <b>Seus lembretes pendentes:</b>\n\n' + linhas.join('\n\n'));
    return;
  }

  if (texto === '/cancelar') {
    _limparSessao(userId);
    enviarMensagem(chatId, '✅ Operacao cancelada. Envie um novo tombamento, foto ou audio quando quiser.');
    return;
  }

  // Se existe sessao ativa aguardando texto/audio de um fluxo, roteia para Fluxos.js
  const sessaoAtiva = _obterSessao(userId);
  if (sessaoAguardaTexto(sessaoAtiva)) {
    tratarMensagemEmFluxo(chatId, userId, message, sessaoAtiva);
    return;
  }

  // Passo 0: Identificacao multimodal do aparelho
  _executarPassoZero(chatId, userId, message);
}

/**
 * Executa o Passo 0: extrai o identificador (foto/audio/texto), busca no DASH e Estoque
 * e apresenta os botoes de acao correspondentes.
 * @param {number|string} chatId
 * @param {number|string} userId
 * @param {Object} message
 */
function _executarPassoZero(chatId, userId, message) {
  var termoBusca = '';
  var origemEntrada = 'TEXTO';

  try {
    if (message.photo && message.photo.length > 0) {
      origemEntrada = 'FOTO';
      enviarMensagem(chatId, '🔍 Lendo etiqueta na foto...');
      const maiorFoto = message.photo[message.photo.length - 1];
      const blobFoto = baixarArquivoTelegram(maiorFoto.file_id);
      const leitura = extrairIdentificadorDeFoto(blobFoto);
      termoBusca = (leitura && leitura.identificador) ? leitura.identificador.trim() : '';

      if (!termoBusca) {
        enviarMensagem(
          chatId,
          '😕 Nao consegui ler o tombamento ou IMEI com seguranca nessa foto.\n' +
            'Tente tirar outra mais de perto ou digite o codigo diretamente.'
        );
        return;
      }
    } else if (message.voice || message.audio) {
      origemEntrada = 'AUDIO';
      enviarMensagem(chatId, '🎧 Transcrevendo audio...');
      const midia = message.voice || message.audio;
      const blobAudio = baixarArquivoTelegram(midia.file_id);
      const leituraAudio = extrairTextoDeAudio(blobAudio, midia.mime_type);
      termoBusca = (leituraAudio && (leituraAudio.identificador || leituraAudio.transcricao))
        ? String(leituraAudio.identificador || leituraAudio.transcricao).trim()
        : '';

      if (!termoBusca) {
        enviarMensagem(chatId, '😕 Nao consegui entender o audio. Tente falar mais perto do microfone ou digite o codigo.');
        return;
      }
    } else if (message.text) {
      termoBusca = message.text.trim();
    } else {
      enviarMensagem(chatId, 'Envie uma foto da etiqueta, um audio ou o texto do tombamento/IMEI.');
      return;
    }

    const resultado = buscarAparelho(termoBusca);

    if (!resultado.encontrado) {
      enviarMensagem(
        chatId,
        '🔎 Aparelho nao encontrado no <b>DASH</b> nem no <b>Estoque</b>.\n' +
          '• Identificador lido (' + origemEntrada + '): <code>' + escaparHtml(termoBusca) + '</code>\n\n' +
          'Confira o codigo e tente novamente.'
      );
      return;
    }

    // Salvar contexto do aparelho encontrado para os proximos passos (Etapas 2 e 3)
    _salvarSessao(userId, {
      etapa: 'ESCOLHER_FLUXO',
      aparelho: resultado
    });

    if (resultado.origem === 'DASH') {
      const d = resultado.dados;
      const msgDash =
        '📱 <b>Aparelho encontrado no DASH</b>\n\n' +
        '• <b>Tombamento:</b> <code>' + escaparHtml(d.tombamento || '-') + '</code>\n' +
        '• <b>Equipamento:</b> ' + escaparHtml(d.equipamento || '-') + ' — ' + escaparHtml(d.modelo || '-') + '\n' +
        '• <b>IMEI:</b> <code>' + escaparHtml(d.imei || '-') + '</code>\n' +
        '• <b>Com:</b> ' + escaparHtml(d.nome || '-') + '\n' +
        '• <b>Gerencia:</b> ' + escaparHtml(d.gerencia || '-') + '\n' +
        '• <b>Localidade:</b> ' + escaparHtml(d.localidade || '-') + '\n\n' +
        'Qual movimentacao deseja fazer?';

      enviarMensagem(chatId, msgDash, {
        inline_keyboard: [
          [
            { text: '📤 Desligamento', callback_data: 'fluxo:desligamento' },
            { text: '🔄 Troca de Dono', callback_data: 'fluxo:troca_dono' }
          ],
          [{ text: '❌ Cancelar', callback_data: 'fluxo:cancelar' }]
        ]
      });
      return;
    }

    if (resultado.origem === 'ESTOQUE') {
      const e = resultado.dados;
      const msgEstoque =
        '📦 <b>Aparelho encontrado no ESTOQUE</b>\n\n' +
        '• <b>Tombamento:</b> <code>' + escaparHtml(e.tombamento || '-') + '</code>\n' +
        '• <b>Equipamento:</b> ' + escaparHtml(e.equipamento || '-') + ' — ' + escaparHtml(e.modelo || '-') + '\n' +
        '• <b>IMEI/Serie:</b> <code>' + escaparHtml(e.imei || '-') + '</code>\n' +
        '• <b>Local:</b> ' + escaparHtml(e.local || '-') + '\n' +
        '• <b>Status:</b> ' + escaparHtml(e.status || '-') + '\n' +
        '• <b>Situacao:</b> ' + escaparHtml(e.situacao || '-') + '\n\n' +
        'O que deseja fazer?';

      enviarMensagem(chatId, msgEstoque, {
        inline_keyboard: [
          [{ text: '📥 Entregar para Funcionario', callback_data: 'fluxo:entrega_estoque' }],
          [{ text: '❌ Cancelar', callback_data: 'fluxo:cancelar' }]
        ]
      });
    }
  } catch (erro) {
    Logger.log('Erro no Passo 0: ' + erro.message + '\n' + erro.stack);
    enviarMensagem(
      chatId,
      '⚠️ Deu um aperreio tecnico ao processar sua solicitacao:\n<code>' + escaparHtml(erro.message) + '</code>'
    );
  }
}

/**
 * Trata cliques nos botoes inline do Telegram.
 * @param {Object} callbackQuery
 */
function _tratarCallback(callbackQuery) {
  const userId = callbackQuery.from && callbackQuery.from.id;
  const chatId = callbackQuery.message && callbackQuery.message.chat && callbackQuery.message.chat.id;
  const messageId = callbackQuery.message && callbackQuery.message.message_id;
  const data = callbackQuery.data || '';

  responderCallback(callbackQuery.id);

  if (!chatId || !userId || !isUsuarioAutorizado(userId)) {
    return;
  }

  if (data === 'fluxo:cancelar') {
    _limparSessao(userId);
    editarMensagem(chatId, messageId, '❌ Operacao cancelada.');
    return;
  }

  // Callbacks de lembretes (lmb:) funcionam mesmo depois de a sessao original expirar
  if (data.indexOf('lmb:') === 0) {
    try {
      tratarCallbackLembrete(chatId, userId, messageId, data);
    } catch (erro) {
      Logger.log('Erro ao tratar callback de lembrete (' + data + '): ' + erro.message + '\n' + erro.stack);
      enviarMensagem(
        chatId,
        '⚠️ Deu um aperreio ao processar o lembrete:\n<code>' + escaparHtml(erro.message) + '</code>'
      );
    }
    return;
  }

  const sessao = _obterSessao(userId);
  if (!sessao || !sessao.aparelho) {
    enviarMensagem(chatId, '⏳ Sessao expirada. Envie novamente a foto, audio ou codigo do aparelho.');
    return;
  }

  try {
    // Roteamento dos Fluxos da Etapa 2 (Desligamento e Entrega de Estoque)
    if (data === 'fluxo:desligamento') {
      iniciarFluxoDesligamento(chatId, userId, messageId, sessao);
      return;
    }

    if (data === 'fluxo:entrega_estoque') {
      iniciarFluxoEntregaEstoque(chatId, userId, messageId, sessao);
      return;
    }

    if (data.indexOf('desl:') === 0) {
      tratarCallbackDesligamento(chatId, userId, messageId, data, sessao);
      return;
    }

    if (data.indexOf('ent:') === 0) {
      tratarCallbackEntregaEstoque(chatId, userId, messageId, data, sessao);
      return;
    }

    // Roteamento do Fluxo da Etapa 3 (Troca de Dono)
    if (data === 'fluxo:troca_dono') {
      iniciarFluxoTrocaDono(chatId, userId, messageId, sessao);
      return;
    }

    if (data.indexOf('trc:') === 0) {
      tratarCallbackTrocaDono(chatId, userId, messageId, data, sessao);
      return;
    }
  } catch (erro) {
    Logger.log('Erro ao tratar callback (' + data + '): ' + erro.message + '\n' + erro.stack);
    enviarMensagem(
      chatId,
      '⚠️ Deu um aperreio ao processar o botao:\n<code>' + escaparHtml(erro.message) + '</code>'
    );
  }
}

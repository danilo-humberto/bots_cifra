/**
 * Lembretes.js
 * Motor de disparo automatico de lembretes agendados via Time-driven Trigger
 * do Google Apps Script, lendo a fila na aba oculta _Bot_Lembretes de BASE_REAL,
 * e permitindo ao tecnico retomar o fluxo pendente com 1 clique no Telegram.
 */

/**
 * Faz o parse seguro do campo PayloadJSON de um lembrete.
 * @param {*} rawPayload
 * @returns {Object|null}
 */
function _parsePayloadLembrete(rawPayload) {
  if (!rawPayload) return null;
  try {
    const obj = JSON.parse(String(rawPayload));
    return obj && typeof obj === 'object' ? obj : null;
  } catch (e) {
    return null;
  }
}

/**
 * Monta o teclado inline de acoes para um lembrete disparado no Telegram.
 * @param {string} id
 * @param {Object|null} payload
 * @returns {Object|null}
 */
function _montarTecladoLembrete(id, payload) {
  if (!id) return null;

  const linhas = [];

  if (payload && payload.tipo === 'RETOMAR_TROCA_DONO') {
    linhas.push([{ text: '▶️ Retomar Troca de Dono', callback_data: 'lmb:retomar:' + id }]);
  } else if (payload && payload.tipo === 'CONSULTAR_APARELHO') {
    linhas.push([{ text: '🔍 Consultar aparelho antigo', callback_data: 'lmb:retomar:' + id }]);
  }

  linhas.push([
    { text: '⏰ Adiar +2h', callback_data: 'lmb:adiar:' + id },
    { text: '✅ Resolvido', callback_data: 'lmb:dispensar:' + id }
  ]);

  return { inline_keyboard: linhas };
}

/**
 * Varre a aba _Bot_Lembretes em BASE_REAL e envia no Telegram todos os lembretes
 * cujo status seja "PENDENTE" e o horario agendado ja tenha chegado.
 *
 * Protegida por LockService para evitar disparo duplicado caso dois triggers se sobreponham.
 * Deve ser executada automaticamente por um Time-driven Trigger (ex: a cada 5 minutos).
 *
 * @returns {{processados: number, enviados: number, erros: number}}
 */
function processarLembretesPendentes() {
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(10000)) {
    Logger.log('processarLembretesPendentes: outra execucao ja esta em andamento.');
    return { processados: 0, enviados: 0, erros: 0 };
  }

  var processados = 0;
  var enviados = 0;
  var erros = 0;

  try {
    const ssBase = SpreadsheetApp.openById(getRequiredProperty('SHEET_ID_BASE_REAL'));
    const aba = ssBase.getSheetByName(CONFIG.ABAS.LEMBRETES);
    if (!aba) {
      return { processados: 0, enviados: 0, erros: 0 };
    }

    const valores = aba.getDataRange().getValues();
    if (valores.length < 2) {
      return { processados: 0, enviados: 0, erros: 0 };
    }

    const mapa = mapearCabecalhos(valores[0]);
    const colId = encontrarIndiceColuna(mapa, ['ID']);
    const colChatId = encontrarIndiceColuna(mapa, ['ChatId', 'Chat ID']);
    const colAgendado = encontrarIndiceColuna(mapa, ['AgendadoParaISO', 'AgendadoPara']);
    const colMensagem = encontrarIndiceColuna(mapa, ['Mensagem']);
    const colStatus = encontrarIndiceColuna(mapa, ['Status']);
    const colPayload = encontrarIndiceColuna(mapa, ['PayloadJSON', 'Payload']);

    if (colChatId === -1 || colAgendado === -1 || colMensagem === -1 || colStatus === -1) {
      throw new Error('Cabecalhos obrigatorios ausentes na aba "' + CONFIG.ABAS.LEMBRETES + '".');
    }

    const agoraMs = new Date().getTime();

    for (var i = 1; i < valores.length; i++) {
      const linha = valores[i];
      const status = normalizarTexto(linha[colStatus]);
      if (status !== 'pendente') continue;

      const rawData = linha[colAgendado];
      const dataAlvo = rawData instanceof Date ? rawData : new Date(String(rawData || '').trim());
      if (isNaN(dataAlvo.getTime())) {
        Logger.log('Lembrete na linha ' + (i + 1) + ' com data invalida: ' + rawData);
        aba.getRange(i + 1, colStatus + 1).setValue('ERRO');
        erros++;
        continue;
      }

      if (dataAlvo.getTime() > agoraMs) {
        continue;
      }

      processados++;
      const id = colId !== -1 ? String(linha[colId] || '').trim() : '';
      const chatId = String(linha[colChatId] || '').trim();
      const mensagem = String(linha[colMensagem] || '').trim();
      const payload = colPayload !== -1 ? _parsePayloadLembrete(linha[colPayload]) : null;
      const dataFormatada = Utilities.formatDate(dataAlvo, CONFIG.TIMEZONE, 'dd/MM/yyyy HH:mm');

      if (!chatId || !mensagem) {
        aba.getRange(i + 1, colStatus + 1).setValue('ERRO');
        erros++;
        continue;
      }

      try {
        const replyMarkup = _montarTecladoLembrete(id, payload);
        enviarMensagem(
          chatId,
          '⏰ <b>LEMBRETE AGENDADO</b>\n\n' +
            escaparHtml(mensagem) +
            '\n\n<i>Agendado para: ' + escaparHtml(dataFormatada) + '</i>',
          replyMarkup
        );
        // Atualiza imediatamente linha a linha para evitar reenvio em caso de falha posterior
        aba.getRange(i + 1, colStatus + 1).setValue('ENVIADO');
        enviados++;
      } catch (erroEnvio) {
        Logger.log('Erro ao enviar lembrete da linha ' + (i + 1) + ': ' + erroEnvio.message);
        // Erros 400/403 do Telegram sao permanentes (chat invalido ou bot bloqueado)
        if (/HTTP 40[03]/.test(erroEnvio.message || '')) {
          aba.getRange(i + 1, colStatus + 1).setValue('ERRO');
        }
        erros++;
      }
    }

    if (processados > 0) {
      Logger.log(
        'processarLembretesPendentes: processados=' + processados + ', enviados=' + enviados + ', erros=' + erros
      );
    }

    return { processados: processados, enviados: enviados, erros: erros };
  } finally {
    lock.releaseLock();
  }
}

/**
 * Busca um lembrete especifico pelo ID na aba _Bot_Lembretes.
 * @param {string} lembreteId
 * @returns {{id: string, chatId: string, userId: string, mensagem: string, status: string, payload: Object|null}|null}
 */
function obterLembretePorId(lembreteId) {
  if (!lembreteId) return null;
  const ssBase = SpreadsheetApp.openById(getRequiredProperty('SHEET_ID_BASE_REAL'));
  const aba = ssBase.getSheetByName(CONFIG.ABAS.LEMBRETES);
  if (!aba) return null;

  const valores = aba.getDataRange().getValues();
  if (valores.length < 2) return null;

  const mapa = mapearCabecalhos(valores[0]);
  const colPayload = encontrarIndiceColuna(mapa, ['PayloadJSON', 'Payload']);

  for (var i = 1; i < valores.length; i++) {
    const linha = valores[i];
    const id = obterValorColuna(linha, mapa, ['ID']);
    if (id === lembreteId) {
      return {
        id: id,
        chatId: obterValorColuna(linha, mapa, ['ChatId', 'Chat ID']),
        userId: obterValorColuna(linha, mapa, ['UserId', 'User ID']),
        mensagem: obterValorColuna(linha, mapa, ['Mensagem']),
        status: obterValorColuna(linha, mapa, ['Status']),
        payload: colPayload !== -1 ? _parsePayloadLembrete(linha[colPayload]) : null
      };
    }
  }

  return null;
}

/**
 * Trata cliques nos botoes inline de um lembrete disparado (prefixo "lmb:").
 * Funciona mesmo apos a sessao original do CacheService ter expirado.
 *
 * @param {number|string} chatId
 * @param {number|string} userId
 * @param {number} messageId
 * @param {string} data
 */
function tratarCallbackLembrete(chatId, userId, messageId, data) {
  const partes = data.split(':');
  const acao = partes[1];
  const lembreteId = partes.slice(2).join(':');

  const lembrete = obterLembretePorId(lembreteId);
  if (!lembrete) {
    editarMensagem(chatId, messageId, '⚠️ Lembrete nao encontrado na base.');
    return;
  }

  if (acao === 'dispensar') {
    editarMensagem(
      chatId,
      messageId,
      '✅ <b>Lembrete marcado como resolvido.</b>\n\n<i>' + escaparHtml(lembrete.mensagem) + '</i>'
    );
    return;
  }

  if (acao === 'adiar') {
    const novaData = new Date(new Date().getTime() + 2 * 60 * 60 * 1000);
    registrarLembrete(chatId, userId, novaData, lembrete.mensagem, lembrete.payload);
    const dataFormatada = Utilities.formatDate(novaData, CONFIG.TIMEZONE, 'dd/MM/yyyy HH:mm');
    editarMensagem(
      chatId,
      messageId,
      '⏰ <b>Lembrete adiado!</b>\n\n' +
        '• <b>Novo horario:</b> ' + escaparHtml(dataFormatada) + '\n' +
        '• <b>Aviso:</b> ' + escaparHtml(lembrete.mensagem)
    );
    return;
  }

  if (acao === 'retomar') {
    _retomarFluxoDoLembrete(chatId, userId, messageId, lembrete);
  }
}

/**
 * Retoma automaticamente o fluxo salvo no payload do lembrete, revalidando os dados
 * atuais nas planilhas (fail-fast) antes de continuar.
 *
 * @param {number|string} chatId
 * @param {number|string} userId
 * @param {number} messageId
 * @param {Object} lembrete
 */
function _retomarFluxoDoLembrete(chatId, userId, messageId, lembrete) {
  const payload = lembrete.payload;
  if (!payload || !payload.tipo) {
    editarMensagem(
      chatId,
      messageId,
      'ℹ️ Este lembrete nao possui atalho de retomada automatica. Envie o tombamento ou IMEI do aparelho para continuar.'
    );
    return;
  }

  const termoBusca = payload.tombamento || payload.imei || '';
  if (!termoBusca) {
    editarMensagem(chatId, messageId, '⚠️ Nao ha tombamento/IMEI salvo neste lembrete.');
    return;
  }

  const resultado = buscarAparelho(termoBusca);
  if (!resultado.encontrado) {
    editarMensagem(
      chatId,
      messageId,
      '🔎 O aparelho <code>' + escaparHtml(termoBusca) + '</code> nao foi mais encontrado no <b>DASH</b> nem no <b>Estoque</b>.\n' +
        'Verifique se ele ja foi movimentado por outro tecnico.'
    );
    return;
  }

  // Caso 1: Retomar Troca de Dono diretamente na etapa de Motivo da Saida
  if (payload.tipo === 'RETOMAR_TROCA_DONO') {
    if (resultado.origem !== 'DASH') {
      editarMensagem(
        chatId,
        messageId,
        '⚠️ O aparelho <code>' + escaparHtml(termoBusca) + '</code> nao esta mais no <b>DASH</b> (agora consta no Estoque).\n' +
          'Envie o codigo dele para iniciar o fluxo adequado.'
      );
      return;
    }

    const dest = payload.destinatario;
    if (!dest || !dest.nome || !dest.localidade) {
      editarMensagem(chatId, messageId, '⚠️ Dados do destinatario ausentes no lembrete. Envie o codigo do aparelho para reiniciar.');
      return;
    }

    const statusRegional = verificarFuncionarioNaRegional(dest);
    if (!statusRegional.encontrado) {
      editarMensagem(
        chatId,
        messageId,
        '⚠️ O destinatario <b>' + escaparHtml(dest.nome) + '</b> nao foi mais encontrado na planilha regional <b>' +
          escaparHtml(dest.localidade) + '</b>.'
      );
      return;
    }

    _salvarSessao(userId, {
      etapa: 'TROCA_MOTIVO_SAIDA',
      aparelho: resultado,
      dadosFluxo: {
        destinatario: dest,
        statusRegional: statusRegional
      }
    });

    const d = resultado.dados;
    const avisoAtual = statusRegional.jaPossuiAparelho && statusRegional.aparelhoAtual
      ? '• <b>Situacao atual do destinatario:</b> ainda possui <code>' +
        escaparHtml(statusRegional.aparelhoAtual.tombamento || statusRegional.aparelhoAtual.modelo || '-') +
        '</code> (sera criada nova linha abaixo).\n'
      : '• <b>Situacao atual do destinatario:</b> sem aparelho no momento (sera preenchido na linha dele).\n';

    editarMensagem(
      chatId,
      messageId,
      '▶️ <b>Retomando Troca de Dono</b>\n\n' +
        '• <b>Aparelho:</b> <code>' + escaparHtml(d.tombamento || '-') + '</code> (' + escaparHtml(d.modelo || '-') + ')\n' +
        '• <b>Dono atual:</b> ' + escaparHtml(d.nome || '-') + ' (' + escaparHtml(d.localidade || '-') + ')\n' +
        '• <b>Destinatario:</b> ' + escaparHtml(dest.nome) + ' (' + escaparHtml(dest.localidade) + ')\n' +
        avisoAtual +
        '\n✍️ Informe o <b>Motivo da SAIDA/DEVOLUCAO</b> referente a <b>' + escaparHtml(d.nome || 'Dono Atual') + '</b> (digite ou envie um audio):'
    );
    return;
  }

  // Caso 2: Consultar aparelho antigo (vindo de lembrete da Entrega de Estoque)
  if (payload.tipo === 'CONSULTAR_APARELHO') {
    _salvarSessao(userId, {
      etapa: 'ESCOLHER_FLUXO',
      aparelho: resultado
    });

    if (resultado.origem === 'DASH') {
      const d = resultado.dados;
      editarMensagem(
        chatId,
        messageId,
        '📱 <b>Aparelho encontrado no DASH</b>\n\n' +
          '• <b>Tombamento:</b> <code>' + escaparHtml(d.tombamento || '-') + '</code>\n' +
          '• <b>Equipamento:</b> ' + escaparHtml(d.equipamento || '-') + ' — ' + escaparHtml(d.modelo || '-') + '\n' +
          '• <b>IMEI:</b> <code>' + escaparHtml(d.imei || '-') + '</code>\n' +
          '• <b>Com:</b> ' + escaparHtml(d.nome || '-') + '\n' +
          '• <b>Gerencia:</b> ' + escaparHtml(d.gerencia || '-') + '\n' +
          '• <b>Localidade:</b> ' + escaparHtml(d.localidade || '-') + '\n\n' +
          'Qual movimentacao deseja fazer?',
        {
          inline_keyboard: [
            [
              { text: '📤 Desligamento', callback_data: 'fluxo:desligamento' },
              { text: '🔄 Troca de Dono', callback_data: 'fluxo:troca_dono' }
            ],
            [{ text: '❌ Cancelar', callback_data: 'fluxo:cancelar' }]
          ]
        }
      );
      return;
    }

    const e = resultado.dados;
    editarMensagem(
      chatId,
      messageId,
      '📦 <b>Aparelho encontrado no ESTOQUE</b>\n\n' +
        '• <b>Tombamento:</b> <code>' + escaparHtml(e.tombamento || '-') + '</code>\n' +
        '• <b>Equipamento:</b> ' + escaparHtml(e.equipamento || '-') + ' — ' + escaparHtml(e.modelo || '-') + '\n' +
        '• <b>Local:</b> ' + escaparHtml(e.local || '-') + ' | <b>Status:</b> ' + escaparHtml(e.status || '-') + '\n\n' +
        'O que deseja fazer?',
      {
        inline_keyboard: [
          [{ text: '📥 Entregar para Funcionario', callback_data: 'fluxo:entrega_estoque' }],
          [{ text: '❌ Cancelar', callback_data: 'fluxo:cancelar' }]
        ]
      }
    );
  }
}

/**
 * Lista os lembretes pendentes de um tecnico especifico (para o comando /lembretes).
 * @param {number|string} userId
 * @returns {Array<{id: string, dataFormatada: string, mensagem: string}>}
 */
function listarLembretesPendentesUsuario(userId) {
  const ssBase = SpreadsheetApp.openById(getRequiredProperty('SHEET_ID_BASE_REAL'));
  const aba = ssBase.getSheetByName(CONFIG.ABAS.LEMBRETES);
  if (!aba) return [];

  const valores = aba.getDataRange().getValues();
  if (valores.length < 2) return [];

  const mapa = mapearCabecalhos(valores[0]);
  const alvoUser = String(userId);
  const pendentes = [];

  for (var i = 1; i < valores.length; i++) {
    const linha = valores[i];
    const status = normalizarTexto(obterValorColuna(linha, mapa, ['Status']));
    const linhaUser = obterValorColuna(linha, mapa, ['UserId', 'User ID']);

    if (status !== 'pendente' || linhaUser !== alvoUser) continue;

    const colAgendado = encontrarIndiceColuna(mapa, ['AgendadoParaISO', 'AgendadoPara']);
    const rawData = colAgendado !== -1 ? linha[colAgendado] : '';
    const dt = rawData instanceof Date ? rawData : new Date(String(rawData || '').trim());
    const dataFormatada = isNaN(dt.getTime())
      ? String(rawData || '-')
      : Utilities.formatDate(dt, CONFIG.TIMEZONE, 'dd/MM/yyyy HH:mm');

    pendentes.push({
      id: obterValorColuna(linha, mapa, ['ID']),
      timestampMs: isNaN(dt.getTime()) ? Number.MAX_SAFE_INTEGER : dt.getTime(),
      dataFormatada: dataFormatada,
      mensagem: obterValorColuna(linha, mapa, ['Mensagem'])
    });
  }

  pendentes.sort(function (a, b) {
    return a.timestampMs - b.timestampMs;
  });

  return pendentes;
}

/**
 * Configura (de forma idempotente) o Time-driven Trigger que executa
 * processarLembretesPendentes a cada 5 minutos.
 * Execute esta funcao manualmente 1 vez no editor do Apps Script.
 */
function configurarTriggerLembretes() {
  removerTriggersLembretes();

  ScriptApp.newTrigger('processarLembretesPendentes')
    .timeBased()
    .everyMinutes(5)
    .create();

  Logger.log('Trigger de lembretes configurado: processarLembretesPendentes a cada 5 minutos.');
}

/**
 * Remove todos os triggers existentes vinculados a processarLembretesPendentes.
 */
function removerTriggersLembretes() {
  const triggers = ScriptApp.getProjectTriggers();
  var removidos = 0;

  for (var i = 0; i < triggers.length; i++) {
    if (triggers[i].getHandlerFunction() === 'processarLembretesPendentes') {
      ScriptApp.deleteTrigger(triggers[i]);
      removidos++;
    }
  }

  if (removidos > 0) {
    Logger.log('Triggers antigos de lembretes removidos: ' + removidos);
  }
}

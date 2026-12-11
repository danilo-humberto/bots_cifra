/**
 * Fluxos.js
 * Maquina de estados conversacional para os fluxos de movimentacao de ativos:
 * - Fluxo 1: Desligamento (Fica na Gerencia ou Volta para Estoque TI)
 * - Fluxo 2: Troca de Dono (com verificacao de aparelho existente e lembrete)
 * - Fluxo 3: Entrega de Estoque para Funcionario (com deteccao de aparelho existente e lembrete)
 */

const ETAPAS_ENTRADA_TEXTO = [
  'DESL_SITUACAO_ESTOQUE',
  'DESL_MOTIVO',
  'TROCA_BUSCAR_FUNC',
  'TROCA_MOTIVO_SAIDA',
  'TROCA_MOTIVO_ENTREGA',
  'TROCA_HORARIO_LEMBRETE',
  'ENT_BUSCAR_FUNC',
  'ENT_MOTIVO',
  'ENT_HORARIO_LEMBRETE'
];

/**
 * Informa se a etapa atual da sessao espera entrada de texto ou audio do tecnico.
 * @param {Object|null} sessao
 * @returns {boolean}
 */
function sessaoAguardaTexto(sessao) {
  return Boolean(sessao && sessao.etapa && ETAPAS_ENTRADA_TEXTO.indexOf(sessao.etapa) !== -1);
}

/**
 * Extrai texto livre de uma mensagem (texto digitado ou audio transcrito via Gemini).
 * @param {number|string} chatId
 * @param {Object} message
 * @returns {string|null} null se o tipo de mensagem nao for suportado ou a transcricao falhar
 */
function _extrairTextoLivreDeMensagem(chatId, message) {
  if (message.text && message.text.trim()) {
    return message.text.trim();
  }

  if (message.voice || message.audio) {
    enviarMensagem(chatId, '🎧 Transcrevendo audio...');
    const midia = message.voice || message.audio;
    const blobAudio = baixarArquivoTelegram(midia.file_id);
    const leitura = extrairTextoDeAudio(blobAudio, midia.mime_type);
    const texto = leitura && (leitura.transcricao || leitura.identificador)
      ? String(leitura.transcricao || leitura.identificador).trim()
      : '';

    if (!texto) {
      enviarMensagem(chatId, '😕 Nao consegui entender o audio. Tente novamente ou digite o texto.');
      return null;
    }

    enviarMensagem(chatId, '📝 Entendi: <i>"' + escaparHtml(texto) + '"</i>');
    return texto;
  }

  enviarMensagem(
    chatId,
    '✍️ Nesta etapa, envie um <b>texto</b> ou um <b>audio</b>.\nSe quiser consultar outro aparelho, envie /cancelar.'
  );
  return null;
}

/**
 * Roteia mensagens de texto/audio quando existe uma sessao ativa aguardando entrada.
 * @param {number|string} chatId
 * @param {number|string} userId
 * @param {Object} message
 * @param {Object} sessao
 */
function tratarMensagemEmFluxo(chatId, userId, message, sessao) {
  try {
    const texto = _extrairTextoLivreDeMensagem(chatId, message);
    if (!texto) return;

    switch (sessao.etapa) {
      case 'DESL_SITUACAO_ESTOQUE':
        _receberSituacaoDesligamento(chatId, userId, sessao, texto);
        break;
      case 'DESL_MOTIVO':
        _receberMotivoDesligamento(chatId, userId, sessao, texto);
        break;
      case 'TROCA_BUSCAR_FUNC':
        _buscarDestinatarioTroca(chatId, userId, sessao, texto);
        break;
      case 'TROCA_MOTIVO_SAIDA':
        _receberMotivoSaidaTroca(chatId, userId, sessao, texto);
        break;
      case 'TROCA_MOTIVO_ENTREGA':
        _receberMotivoEntregaTroca(chatId, userId, sessao, texto);
        break;
      case 'TROCA_HORARIO_LEMBRETE':
        _receberHorarioLembreteTroca(chatId, userId, sessao, texto);
        break;
      case 'ENT_BUSCAR_FUNC':
        _buscarDestinatarioEntrega(chatId, userId, sessao, texto);
        break;
      case 'ENT_MOTIVO':
        _receberMotivoEntrega(chatId, userId, sessao, texto);
        break;
      case 'ENT_HORARIO_LEMBRETE':
        _receberHorarioLembreteEntrega(chatId, userId, sessao, texto);
        break;
      default:
        enviarMensagem(chatId, '👆 Use os botoes acima para continuar ou envie /cancelar para recomeçar.');
        break;
    }
  } catch (erro) {
    Logger.log('Erro ao tratar mensagem em fluxo (' + sessao.etapa + '): ' + erro.message + '\n' + erro.stack);
    enviarMensagem(
      chatId,
      '⚠️ Deu um aperreio ao processar sua resposta:\n<code>' + escaparHtml(erro.message) + '</code>'
    );
  }
}

// ============================================================================
// FLUXO 1 — DESLIGAMENTO
// ============================================================================

/**
 * Inicia o Fluxo 1 (Desligamento) perguntando o destino do aparelho.
 */
function iniciarFluxoDesligamento(chatId, userId, messageId, sessao) {
  if (!sessao.aparelho || sessao.aparelho.origem !== 'DASH') {
    enviarMensagem(chatId, '⚠️ O desligamento so se aplica a aparelhos encontrados no DASH.');
    return;
  }

  sessao.etapa = 'DESL_DESTINO';
  sessao.dadosFluxo = {};
  _salvarSessao(userId, sessao);

  const d = sessao.aparelho.dados;
  editarMensagem(
    chatId,
    messageId,
    '📤 <b>Fluxo: Desligamento</b>\n\n' +
      '• <b>Aparelho:</b> <code>' + escaparHtml(d.tombamento || '-') + '</code> (' + escaparHtml(d.modelo || '-') + ')\n' +
      '• <b>Funcionario:</b> ' + escaparHtml(d.nome || '-') + '\n' +
      '• <b>Localidade:</b> ' + escaparHtml(d.localidade || '-') + '\n\n' +
      'Qual sera o destino do aparelho?',
    {
      inline_keyboard: [
        [{ text: '🏢 Fica na Gerencia', callback_data: 'desl:dest:gerencia' }],
        [{ text: '📦 Volta para Estoque TI', callback_data: 'desl:dest:estoque' }],
        [{ text: '❌ Cancelar', callback_data: 'fluxo:cancelar' }]
      ]
    }
  );
}

/**
 * Trata todos os callbacks inline do Fluxo 1 (prefixo "desl:").
 */
function tratarCallbackDesligamento(chatId, userId, messageId, data, sessao) {
  sessao.dadosFluxo = sessao.dadosFluxo || {};

  // 1. Escolha do destino: Gerencia ou Estoque TI
  if (data === 'desl:dest:gerencia') {
    sessao.dadosFluxo.destino = 'GERENCIA';
    sessao.etapa = 'DESL_ESTADO_GERENCIA';
    _salvarSessao(userId, sessao);

    editarMensagem(
      chatId,
      messageId,
      '🏢 <b>Destino: Fica na Gerencia</b>\n\nQual o estado atual do aparelho?',
      {
        inline_keyboard: [
          [
            { text: '✅ Normal', callback_data: 'desl:est:normal' },
            { text: '⚠️ Quebrado', callback_data: 'desl:est:quebrado' }
          ],
          [{ text: '❌ Cancelar', callback_data: 'fluxo:cancelar' }]
        ]
      }
    );
    return;
  }

  if (data === 'desl:dest:estoque') {
    sessao.dadosFluxo.destino = 'ESTOQUE';
    sessao.etapa = 'DESL_LOCAL_ESTOQUE';
    _salvarSessao(userId, sessao);

    const botoesLocais = CONFIG.LOCAIS_ESTOQUE.map(function (local, idx) {
      return [{ text: '📍 ' + local, callback_data: 'desl:loc:' + idx }];
    });
    botoesLocais.push([{ text: '❌ Cancelar', callback_data: 'fluxo:cancelar' }]);

    editarMensagem(
      chatId,
      messageId,
      '📦 <b>Destino: Volta para Estoque TI</b>\n\nSelecione o <b>Local</b> do estoque:',
      { inline_keyboard: botoesLocais }
    );
    return;
  }

  // 2A. Estado na Gerencia (Normal ou Quebrado)
  if (data === 'desl:est:normal' || data === 'desl:est:quebrado') {
    sessao.dadosFluxo.estadoGerencia = data === 'desl:est:quebrado' ? 'QUEBRADO' : 'NORMAL';
    sessao.etapa = 'DESL_MOTIVO';
    _salvarSessao(userId, sessao);

    const rotuloEstado = sessao.dadosFluxo.estadoGerencia === 'QUEBRADO' ? 'Quebrado' : 'Normal';
    editarMensagem(
      chatId,
      messageId,
      '🏢 <b>Destino: Fica na Gerencia</b> (' + rotuloEstado + ')\n\n' +
        '✍️ Agora informe o <b>Motivo da movimentação</b> (digite ou envie um áudio):'
    );
    return;
  }

  // 2B. Local do Estoque TI
  if (data.indexOf('desl:loc:') === 0) {
    const idxLoc = parseInt(data.replace('desl:loc:', ''), 10);
    const localEscolhido = CONFIG.LOCAIS_ESTOQUE[idxLoc];
    if (!localEscolhido) {
      enviarMensagem(chatId, '⚠️ Opcao de local invalida. Tente novamente.');
      return;
    }

    sessao.dadosFluxo.localEstoque = localEscolhido;
    sessao.etapa = 'DESL_STATUS_ESTOQUE';
    _salvarSessao(userId, sessao);

    const botoesStatus = CONFIG.STATUS_ESTOQUE.map(function (st, idx) {
      return [{ text: st, callback_data: 'desl:st:' + idx }];
    });
    botoesStatus.push([{ text: '❌ Cancelar', callback_data: 'fluxo:cancelar' }]);

    editarMensagem(
      chatId,
      messageId,
      '📦 <b>Estoque TI — Local:</b> ' + escaparHtml(localEscolhido) + '\n\n' +
        'Selecione o <b>Status</b> do aparelho no estoque:',
      { inline_keyboard: botoesStatus }
    );
    return;
  }

  // 2C. Status do Estoque TI
  if (data.indexOf('desl:st:') === 0) {
    const idxSt = parseInt(data.replace('desl:st:', ''), 10);
    const statusEscolhido = CONFIG.STATUS_ESTOQUE[idxSt];
    if (!statusEscolhido) {
      enviarMensagem(chatId, '⚠️ Opcao de status invalida. Tente novamente.');
      return;
    }

    sessao.dadosFluxo.statusEstoque = statusEscolhido;
    sessao.etapa = 'DESL_SITUACAO_ESTOQUE';
    _salvarSessao(userId, sessao);

    editarMensagem(
      chatId,
      messageId,
      '📦 <b>Estoque TI</b> — ' + escaparHtml(sessao.dadosFluxo.localEstoque) + ' | ' + escaparHtml(statusEscolhido) + '\n\n' +
        '✍️ Descreva a <b>Situacao</b> fisica/tecnica do aparelho (digite ou envie um audio):'
    );
    return;
  }

  // 3. Confirmacao final do Desligamento (protegida por LockService)
  if (data === 'desl:confirmar') {
    _confirmarDesligamento(chatId, userId, messageId);
  }
}

function _receberSituacaoDesligamento(chatId, userId, sessao, situacao) {
  sessao.dadosFluxo.situacaoEstoque = situacao;
  sessao.etapa = 'DESL_MOTIVO';
  _salvarSessao(userId, sessao);

  enviarMensagem(
    chatId,
    '✅ Situação registrada.\n\n✍️ Agora informe o <b>Motivo da movimentação</b> (digite ou envie um áudio):'
  );
}

function _receberMotivoDesligamento(chatId, userId, sessao, motivo) {
  sessao.dadosFluxo.motivo = motivo;
  sessao.etapa = 'DESL_CONFIRMAR';
  _salvarSessao(userId, sessao);

  const d = sessao.aparelho.dados;
  const f = sessao.dadosFluxo;

  var blocoDestino = '';
  if (f.destino === 'GERENCIA') {
    const nomeFinal =
      f.estadoGerencia === 'QUEBRADO'
        ? CONFIG.TEXTOS_ESPECIAIS.APARELHO_QUEBRADO_NA_GERENCIA
        : CONFIG.TEXTOS_ESPECIAIS.APARELHO_NA_GERENCIA;
    blocoDestino =
      '• <b>Destino:</b> Fica na Gerencia (' + (f.estadoGerencia === 'QUEBRADO' ? 'Quebrado' : 'Normal') + ')\n' +
      '• <b>Acao na Regional (' + escaparHtml(d.localidade) + '):</b> Nome vira <code>' + escaparHtml(nomeFinal) + '</code>\n';
  } else {
    blocoDestino =
      '• <b>Destino:</b> Volta para Estoque TI\n' +
      '• <b>Local:</b> ' + escaparHtml(f.localEstoque) + '\n' +
      '• <b>Status:</b> ' + escaparHtml(f.statusEstoque) + '\n' +
      '• <b>Situacao:</b> ' + escaparHtml(f.situacaoEstoque) + '\n' +
      '• <b>Acao na Regional (' + escaparHtml(d.localidade) + '):</b> Apagar linha do aparelho\n';
  }

  const resumo =
    '📋 <b>CONFIRMACAO — DESLIGAMENTO</b>\n\n' +
    '• <b>Tombamento:</b> <code>' + escaparHtml(d.tombamento || '-') + '</code>\n' +
    '• <b>Aparelho:</b> ' + escaparHtml(d.equipamento || '-') + ' — ' + escaparHtml(d.modelo || '-') + '\n' +
    '• <b>IMEI:</b> <code>' + escaparHtml(d.imei || '-') + '</code>\n' +
    '• <b>Funcionario:</b> ' + escaparHtml(d.nome || '-') + '\n' +
    '• <b>Gerencia:</b> ' + escaparHtml(d.gerencia || '-') + '\n' +
    '• <b>Motivo:</b> ' + escaparHtml(f.motivo) + '\n' +
    blocoDestino +
    '• <b>BASE_REAL:</b> Copiar para <i>Desligados</i> + registrar em <i>Movimentacoes</i>' +
    (f.destino === 'ESTOQUE' ? ' + adicionar em <i>Estoque</i>' : '') +
    '\n\nConfirma a execucao nas planilhas?';

  enviarMensagem(chatId, resumo, {
    inline_keyboard: [
      [
        { text: '✅ Confirmar', callback_data: 'desl:confirmar' },
        { text: '❌ Cancelar', callback_data: 'fluxo:cancelar' }
      ]
    ]
  });
}

function _confirmarDesligamento(chatId, userId, messageId) {
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(15000)) {
    enviarMensagem(chatId, '⏳ Outra operacao esta em andamento. Aguarde alguns segundos e tente novamente.');
    return;
  }

  try {
    const sessao = _obterSessao(userId);
    if (!sessao || sessao.etapa !== 'DESL_CONFIRMAR') {
      return;
    }

    // Marca como em execucao para impedir duplo clique
    sessao.etapa = 'EXECUTANDO';
    _salvarSessao(userId, sessao);

    editarMensagem(chatId, messageId, '⏳ Atualizando planilhas do desligamento...');

    const resultado = executarDesligamento(sessao.aparelho, sessao.dadosFluxo);
    _limparSessao(userId);

    const d = sessao.aparelho.dados;
    var detalheFinal = '';
    if (resultado.destino === 'GERENCIA') {
      detalheFinal =
        '• Regional <b>' + escaparHtml(resultado.localidade) + '</b>: Nome atualizado para <code>' +
        escaparHtml(resultado.novoNomeRegional) + '</code>.';
    } else {
      detalheFinal =
        '• Adicionado em <b>BASE_REAL &gt; Estoque</b> (' + escaparHtml(resultado.localEstoque) + ' / ' +
        escaparHtml(resultado.statusEstoque) + ').\n' +
        '• Linha removida da regional <b>' + escaparHtml(resultado.localidade) + '</b>.';
    }

    editarMensagem(
      chatId,
      messageId,
      '✅ <b>Desligamento concluido com sucesso!</b>\n\n' +
        '• <b>Tombamento:</b> <code>' + escaparHtml(d.tombamento || '-') + '</code>\n' +
        '• Linha copiada para <b>BASE_REAL &gt; Desligados</b>.\n' +
        '• Registro salvo em <b>BASE_REAL &gt; Movimentacoes</b>.\n' +
        detalheFinal
    );
  } catch (erro) {
    Logger.log('Erro ao confirmar desligamento: ' + erro.message + '\n' + erro.stack);
    _limparSessao(userId);
    enviarMensagem(
      chatId,
      '❌ <b>Falha ao executar desligamento:</b>\n<code>' + escaparHtml(erro.message) + '</code>'
    );
  } finally {
    lock.releaseLock();
  }
}

// ============================================================================
// FLUXO 3 — ENTREGA DE ESTOQUE PARA FUNCIONARIO
// ============================================================================

/**
 * Inicia o Fluxo 3 (Entrega de Estoque) solicitando o nome do destinatario.
 */
function iniciarFluxoEntregaEstoque(chatId, userId, messageId, sessao) {
  if (!sessao.aparelho || sessao.aparelho.origem !== 'ESTOQUE') {
    enviarMensagem(chatId, '⚠️ A entrega de estoque so se aplica a aparelhos encontrados em BASE_REAL > Estoque.');
    return;
  }

  sessao.etapa = 'ENT_BUSCAR_FUNC';
  sessao.dadosFluxo = {};
  _salvarSessao(userId, sessao);

  const e = sessao.aparelho.dados;
  editarMensagem(
    chatId,
    messageId,
    '📥 <b>Fluxo: Entrega de Estoque para Funcionario</b>\n\n' +
      '• <b>Aparelho:</b> <code>' + escaparHtml(e.tombamento || '-') + '</code> (' + escaparHtml(e.modelo || '-') + ')\n' +
      '• <b>Local atual:</b> ' + escaparHtml(e.local || '-') + '\n\n' +
      '👤 Digite ou envie um audio com o <b>nome</b> (ou parte do nome) do funcionario destinatario:'
  );
}

function _buscarDestinatarioEntrega(chatId, userId, sessao, termoNome) {
  const candidatos = buscarFuncionariosNoDash(termoNome);

  if (!candidatos || candidatos.length === 0) {
    enviarMensagem(
      chatId,
      '🔎 Nenhum funcionario encontrado no <b>DASH</b> com "<code>' + escaparHtml(termoNome) + '</code>".\n' +
        'Tente digitar apenas o primeiro nome ou sobrenome, ou envie /cancelar.'
    );
    return;
  }

  const limite = Math.min(candidatos.length, 10);
  const selecionaveis = candidatos.slice(0, limite);

  sessao.dadosFluxo = sessao.dadosFluxo || {};
  sessao.dadosFluxo.candidatos = selecionaveis;
  sessao.etapa = 'ENT_ESCOLHER_FUNC';
  _salvarSessao(userId, sessao);

  const botoes = selecionaveis.map(function (c, idx) {
    const rotulo = (c.nome + ' - ' + (c.gerencia || '-') + ' - ' + (c.localidade || '-')).substring(0, 60);
    return [{ text: rotulo, callback_data: 'ent:func:' + idx }];
  });
  botoes.push([{ text: '❌ Cancelar', callback_data: 'fluxo:cancelar' }]);

  const avisoExtra =
    candidatos.length > limite
      ? '\n<i>(Mostrando os ' + limite + ' primeiros resultados de ' + candidatos.length + '. Se nao aparecer, envie /cancelar e digite um nome mais especifico.)</i>'
      : '';

  enviarMensagem(
    chatId,
    '👤 Selecione o <b>funcionario destinatario</b>:' + avisoExtra,
    { inline_keyboard: botoes }
  );
}

/**
 * Trata todos os callbacks inline do Fluxo 3 (prefixo "ent:").
 */
function tratarCallbackEntregaEstoque(chatId, userId, messageId, data, sessao) {
  sessao.dadosFluxo = sessao.dadosFluxo || {};

  // 1. Selecao do funcionario na desambiguacao
  if (data.indexOf('ent:func:') === 0) {
    const idx = parseInt(data.replace('ent:func:', ''), 10);
    const candidatos = sessao.dadosFluxo.candidatos || [];
    const destinatario = candidatos[idx];

    if (!destinatario) {
      enviarMensagem(chatId, '⚠️ Opcao de funcionario invalida. Envie /cancelar e tente novamente.');
      return;
    }

    const statusRegional = verificarFuncionarioNaRegional(destinatario);
    if (!statusRegional.encontrado) {
      editarMensagem(
        chatId,
        messageId,
        '⚠️ O funcionario <b>' + escaparHtml(destinatario.nome) + '</b> aparece no DASH em <b>' +
          escaparHtml(destinatario.localidade) + '</b>, mas nao foi encontrado na planilha regional correspondente.\n\n' +
          'Verifique a sincronizacao das planilhas ou envie outro nome.'
      );
      sessao.etapa = 'ENT_BUSCAR_FUNC';
      _salvarSessao(userId, sessao);
      return;
    }

    sessao.dadosFluxo.destinatario = destinatario;
    sessao.dadosFluxo.statusRegional = statusRegional;
    delete sessao.dadosFluxo.candidatos;
    sessao.etapa = 'ENT_MOTIVO';
    _salvarSessao(userId, sessao);

    var avisoAparelhoAtual = '';
    if (statusRegional.jaPossuiAparelho && statusRegional.aparelhoAtual) {
      const ant = statusRegional.aparelhoAtual;
      avisoAparelhoAtual =
        '\n⚠️ <b>Atencao:</b> Este funcionario ja possui aparelho atrelado (' +
        escaparHtml(ant.tombamento || ant.modelo || 'sem tombo') + ').\n' +
        'Ao confirmar, a linha sera duplicada, o aparelho antigo ficara como <code>(verificar depois)</code> e vou pedir um horario de lembrete.\n';
    }

    editarMensagem(
      chatId,
      messageId,
      '👤 <b>Destinatario selecionado:</b> ' + escaparHtml(destinatario.nome) + '\n' +
        '• <b>Gerencia:</b> ' + escaparHtml(destinatario.gerencia || '-') + '\n' +
        '• <b>Localidade:</b> ' + escaparHtml(destinatario.localidade || '-') + '\n' +
        avisoAparelhoAtual +
        '\n✍️ Informe o <b>Motivo da movimentação</b> (digite ou envie um áudio):'
    );
    return;
  }

  // 2. Confirmacao final da Entrega de Estoque
  if (data === 'ent:confirmar') {
    _confirmarEntregaEstoque(chatId, userId, messageId);
    return;
  }

  // 3. Atalhos de agendamento de lembrete (apos duplicacao de linha)
  if (data === 'ent:lmb:2h' || data === 'ent:lmb:amanha9' || data === 'ent:lmb:pular') {
    _tratarBotaoLembreteEntrega(chatId, userId, messageId, data, sessao);
  }
}

function _receberMotivoEntrega(chatId, userId, sessao, motivo) {
  sessao.dadosFluxo.motivo = motivo;
  sessao.etapa = 'ENT_CONFIRMAR';
  _salvarSessao(userId, sessao);

  const e = sessao.aparelho.dados;
  const dest = sessao.dadosFluxo.destinatario;
  const statusReg = sessao.dadosFluxo.statusRegional || {};

  var blocoAlerta = '';
  if (statusReg.jaPossuiAparelho && statusReg.aparelhoAtual) {
    const ant = statusReg.aparelhoAtual;
    blocoAlerta =
      '\n⚠️ <b>ALERTA DE APARELHO EXISTENTE:</b>\n' +
      '• Aparelho atual: <code>' + escaparHtml(ant.tombamento || '-') + '</code> (' + escaparHtml(ant.modelo || '-') + ')\n' +
      '• A linha sera duplicada: o antigo ficara como <code>(verificar depois)</code> e o novo ira para <b>' +
      escaparHtml(dest.nome) + '</b>.\n' +
      '• Em seguida, solicitarei o horario para agendar um <b>lembrete no Telegram</b>.\n';
  }

  const resumo =
    '📋 <b>CONFIRMACAO — ENTREGA DE ESTOQUE</b>\n\n' +
    '• <b>Tombamento:</b> <code>' + escaparHtml(e.tombamento || '-') + '</code>\n' +
    '• <b>Aparelho:</b> ' + escaparHtml(e.equipamento || '-') + ' — ' + escaparHtml(e.modelo || '-') + '\n' +
    '• <b>IMEI/Serie:</b> <code>' + escaparHtml(e.imei || '-') + '</code>\n' +
    '• <b>Saindo de:</b> Estoque (' + escaparHtml(e.local || '-') + ')\n' +
    '• <b>Destinatario:</b> ' + escaparHtml(dest.nome) + '\n' +
    '• <b>Gerencia / Localidade:</b> ' + escaparHtml(dest.gerencia || '-') + ' / ' + escaparHtml(dest.localidade) + '\n' +
    '• <b>Motivo:</b> ' + escaparHtml(motivo) + '\n' +
    blocoAlerta +
    '\n• <b>Acoes:</b> Registrar em <i>Movimentacoes</i>, atualizar regional <b>' +
    escaparHtml(dest.localidade) + '</b> e remover linha do <i>Estoque</i>.\n\n' +
    'Confirma a entrega?';

  enviarMensagem(chatId, resumo, {
    inline_keyboard: [
      [
        { text: '✅ Confirmar', callback_data: 'ent:confirmar' },
        { text: '❌ Cancelar', callback_data: 'fluxo:cancelar' }
      ]
    ]
  });
}

function _confirmarEntregaEstoque(chatId, userId, messageId) {
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(15000)) {
    enviarMensagem(chatId, '⏳ Outra operacao esta em andamento. Aguarde alguns segundos e tente novamente.');
    return;
  }

  try {
    const sessao = _obterSessao(userId);
    if (!sessao || sessao.etapa !== 'ENT_CONFIRMAR') {
      return;
    }

    sessao.etapa = 'EXECUTANDO';
    _salvarSessao(userId, sessao);

    editarMensagem(chatId, messageId, '⏳ Atualizando planilhas da entrega...');

    const resultado = executarEntregaEstoque(sessao.aparelho, sessao.dadosFluxo);
    const e = sessao.aparelho.dados;
    const dest = sessao.dadosFluxo.destinatario;

    if (!resultado.duplicouLinha) {
      _limparSessao(userId);
      editarMensagem(
        chatId,
        messageId,
        '✅ <b>Entrega de estoque concluida com sucesso!</b>\n\n' +
          '• <b>Aparelho:</b> <code>' + escaparHtml(e.tombamento || '-') + '</code> (' + escaparHtml(e.modelo || '-') + ')\n' +
          '• <b>Entregue para:</b> ' + escaparHtml(dest.nome) + ' (' + escaparHtml(resultado.localidade) + ')\n' +
          '• Registro salvo em <b>BASE_REAL &gt; Movimentacoes</b>.\n' +
          '• Linha removida de <b>BASE_REAL &gt; Estoque</b>.'
      );
      return;
    }

    // Duplicou linha (ja tinha aparelho) -> pedir horario do lembrete
    sessao.etapa = 'ENT_HORARIO_LEMBRETE';
    sessao.dadosFluxo.aparelhoAntigo = resultado.aparelhoAntigo;
    _salvarSessao(userId, sessao);

    const ant = resultado.aparelhoAntigo || {};
    editarMensagem(
      chatId,
      messageId,
      '✅ <b>Entrega concluida e linha duplicada!</b>\n\n' +
        '• <b>Novo aparelho:</b> <code>' + escaparHtml(e.tombamento || '-') + '</code> atribuido a <b>' + escaparHtml(dest.nome) + '</b>.\n' +
        '• <b>Aparelho antigo:</b> <code>' + escaparHtml(ant.tombamento || '-') + '</code> marcado como <code>(verificar depois)</code> em <b>' + escaparHtml(resultado.localidade) + '</b>.\n' +
        '• Registro salvo em <i>Movimentacoes</i> e removido do <i>Estoque</i>.\n\n' +
        '⏰ <b>Quando deseja receber o lembrete para verificar o aparelho antigo?</b>\n' +
        'Escolha um atalho abaixo ou digite no formato <code>dd/MM/yyyy HH:mm</code> (ou apenas <code>HH:mm</code> para hoje):',
      {
        inline_keyboard: [
          [
            { text: '⏰ Em 2 horas', callback_data: 'ent:lmb:2h' },
            { text: '📅 Amanha 09:00', callback_data: 'ent:lmb:amanha9' }
          ],
          [{ text: '⏭️ Pular lembrete', callback_data: 'ent:lmb:pular' }]
        ]
      }
    );
  } catch (erro) {
    Logger.log('Erro ao confirmar entrega de estoque: ' + erro.message + '\n' + erro.stack);
    _limparSessao(userId);
    enviarMensagem(
      chatId,
      '❌ <b>Falha ao executar entrega de estoque:</b>\n<code>' + escaparHtml(erro.message) + '</code>'
    );
  } finally {
    lock.releaseLock();
  }
}

function _montarMensagemLembreteEntrega(sessao) {
  const dest = sessao.dadosFluxo.destinatario;
  const ant = sessao.dadosFluxo.aparelhoAntigo || {};
  const novo = sessao.aparelho.dados;
  return (
    'Lembrete de verificacao: ' +
    dest.nome +
    ' (' + dest.localidade + ') recebeu o aparelho ' +
    (novo.tombamento || novo.modelo) +
    '. Verificar situacao do aparelho antigo ' +
    (ant.tombamento || ant.modelo || 'sem tombo') +
    ' marcado como "(verificar depois)".'
  );
}

function _montarPayloadLembreteEntrega(sessao) {
  const ant = sessao.dadosFluxo.aparelhoAntigo || {};
  return {
    tipo: 'CONSULTAR_APARELHO',
    tombamento: ant.tombamento || '',
    imei: ant.imei || ''
  };
}

function _tratarBotaoLembreteEntrega(chatId, userId, messageId, data, sessao) {
  if (sessao.etapa !== 'ENT_HORARIO_LEMBRETE') return;

  if (data === 'ent:lmb:pular') {
    _limparSessao(userId);
    editarMensagem(chatId, messageId, '✅ Entrega finalizada sem agendamento de lembrete.');
    return;
  }

  var dataAlvo;
  if (data === 'ent:lmb:2h') {
    dataAlvo = new Date(new Date().getTime() + 2 * 60 * 60 * 1000);
  } else {
    // Amanha as 09:00 no fuso America/Recife (UTC-03:00)
    const amanha = new Date(new Date().getTime() + 24 * 60 * 60 * 1000);
    const dataIso = Utilities.formatDate(amanha, CONFIG.TIMEZONE, 'yyyy-MM-dd');
    dataAlvo = new Date(dataIso + 'T09:00:00-03:00');
  }

  const msgLembrete = _montarMensagemLembreteEntrega(sessao);
  const payload = _montarPayloadLembreteEntrega(sessao);
  registrarLembrete(chatId, userId, dataAlvo, msgLembrete, payload);
  _limparSessao(userId);

  const dataFormatada = Utilities.formatDate(dataAlvo, CONFIG.TIMEZONE, 'dd/MM/yyyy HH:mm');
  editarMensagem(
    chatId,
    messageId,
    '⏰ <b>Lembrete agendado com sucesso!</b>\n\n' +
      '• <b>Para:</b> ' + escaparHtml(dataFormatada) + '\n' +
      '• <b>Aviso:</b> ' + escaparHtml(msgLembrete) + '\n\n' +
      '<i>Quando disparar, ele vira com botao para consultar o aparelho antigo direto.</i>'
  );
}

function _receberHorarioLembreteEntrega(chatId, userId, sessao, texto) {
  const dataAlvo = _interpretarDataHoraLembrete(texto);
  if (!dataAlvo) {
    enviarMensagem(
      chatId,
      '⚠️ Nao consegui entender a data/horario.\n' +
        'Use <code>dd/MM/yyyy HH:mm</code> (ex: <code>10/12/2026 14:30</code>) ou apenas <code>HH:mm</code> (ex: <code>16:00</code>), ' +
        'ou clique em um dos botoes acima.'
    );
    return;
  }

  const msgLembrete = _montarMensagemLembreteEntrega(sessao);
  const payload = _montarPayloadLembreteEntrega(sessao);
  registrarLembrete(chatId, userId, dataAlvo, msgLembrete, payload);
  _limparSessao(userId);

  const dataFormatada = Utilities.formatDate(dataAlvo, CONFIG.TIMEZONE, 'dd/MM/yyyy HH:mm');
  enviarMensagem(
    chatId,
    '⏰ <b>Lembrete agendado com sucesso!</b>\n\n' +
      '• <b>Para:</b> ' + escaparHtml(dataFormatada) + '\n' +
      '• <b>Aviso:</b> ' + escaparHtml(msgLembrete) + '\n\n' +
      '<i>Quando disparar, ele vira com botao para consultar o aparelho antigo direto.</i>'
  );
}

/**
 * Converte texto de horario ("HH:mm", "14h30", "dd/MM HH:mm", "dd/MM/yyyy HH:mm",
 * "amanha 09:00", "hoje 16h", "em 2 horas", "daqui a 30 minutos") em Date no fuso -03:00.
 * @param {string} texto
 * @returns {Date|null}
 */
function _interpretarDataHoraLembrete(texto) {
  const limpo = String(texto || '').trim();
  if (!limpo) return null;

  const norm = normalizarTexto(limpo).replace(/\s+/g, ' ');
  const agora = new Date();

  // 1. Formato relativo: "em 2 horas", "daqui a 30 minutos", "2h", "45 min"
  const matchRelativo = norm.match(/^(?:(?:em|daqui a|daqui)\s+)?(\d{1,3})\s*(h|hr|hrs|hora|horas|m|min|mins|minuto|minutos)$/);
  if (matchRelativo) {
    const qtd = parseInt(matchRelativo[1], 10);
    const unidade = matchRelativo[2];
    if (qtd <= 0) return null;
    const ms = unidade.indexOf('h') === 0 ? qtd * 60 * 60 * 1000 : qtd * 60 * 1000;
    return new Date(agora.getTime() + ms);
  }

  // 2. Formato "hoje/amanha [as] HH:mm" ou "hoje/amanha [as] HHh[mm]"
  const matchDiaRelativo = norm.match(/^(hoje|amanha)\s+(?:as\s+)?(\d{1,2})(?::(\d{2})|h(\d{2})?)?$/);
  if (matchDiaRelativo) {
    const ehAmanha = matchDiaRelativo[1] === 'amanha';
    const h = parseInt(matchDiaRelativo[2], 10);
    const m = parseInt(matchDiaRelativo[3] || matchDiaRelativo[4] || '0', 10);
    if (h < 0 || h > 23 || m < 0 || m > 59) return null;

    const baseDate = ehAmanha ? new Date(agora.getTime() + 24 * 60 * 60 * 1000) : agora;
    const diaIso = Utilities.formatDate(baseDate, CONFIG.TIMEZONE, 'yyyy-MM-dd');
    return new Date(diaIso + 'T' + _pad2(h) + ':' + _pad2(m) + ':00-03:00');
  }

  // 3. Formato HH:mm ou HHh / HHhMM (hoje; se ja passou, amanha)
  const matchHora = norm.match(/^(?:as\s+)?(\d{1,2})(?::(\d{2})|h(\d{2})?)$/);
  if (matchHora) {
    const h = parseInt(matchHora[1], 10);
    const m = parseInt(matchHora[2] || matchHora[3] || '0', 10);
    if (h < 0 || h > 23 || m < 0 || m > 59) return null;

    const hojeIso = Utilities.formatDate(agora, CONFIG.TIMEZONE, 'yyyy-MM-dd');
    var candidato = new Date(hojeIso + 'T' + _pad2(h) + ':' + _pad2(m) + ':00-03:00');
    if (candidato.getTime() <= agora.getTime()) {
      candidato = new Date(candidato.getTime() + 24 * 60 * 60 * 1000);
    }
    return candidato;
  }

  // 4. Formato dd/MM/yyyy HH:mm ou dd/MM HH:mm (tambem aceita "as" e "14h30")
  const matchDataHora = norm.match(
    /^(\d{1,2})\/(\d{1,2})(?:\/(\d{4}))?\s+(?:as\s+)?(\d{1,2})(?::(\d{2})|h(\d{2})?)$/
  );
  if (matchDataHora) {
    const dia = parseInt(matchDataHora[1], 10);
    const mes = parseInt(matchDataHora[2], 10);
    const ano = matchDataHora[3]
      ? parseInt(matchDataHora[3], 10)
      : parseInt(Utilities.formatDate(agora, CONFIG.TIMEZONE, 'yyyy'), 10);
    const hora = parseInt(matchDataHora[4], 10);
    const min = parseInt(matchDataHora[5] || matchDataHora[6] || '0', 10);

    if (mes < 1 || mes > 12 || dia < 1 || dia > 31 || hora < 0 || hora > 23 || min < 0 || min > 59) {
      return null;
    }

    const dt = new Date(
      ano + '-' + _pad2(mes) + '-' + _pad2(dia) + 'T' + _pad2(hora) + ':' + _pad2(min) + ':00-03:00'
    );
    return isNaN(dt.getTime()) ? null : dt;
  }

  return null;
}

function _pad2(n) {
  return n < 10 ? '0' + n : String(n);
}

// ============================================================================
// FLUXO 2 — TROCA DE DONO
// ============================================================================

/**
 * Inicia o Fluxo 2 (Troca de Dono) solicitando o nome do destinatario.
 */
function iniciarFluxoTrocaDono(chatId, userId, messageId, sessao) {
  if (!sessao.aparelho || sessao.aparelho.origem !== 'DASH') {
    enviarMensagem(chatId, '⚠️ A troca de dono so se aplica a aparelhos encontrados no DASH.');
    return;
  }

  sessao.etapa = 'TROCA_BUSCAR_FUNC';
  sessao.dadosFluxo = {};
  _salvarSessao(userId, sessao);

  const d = sessao.aparelho.dados;
  editarMensagem(
    chatId,
    messageId,
    '🔄 <b>Fluxo: Troca de Dono</b>\n\n' +
      '• <b>Aparelho:</b> <code>' + escaparHtml(d.tombamento || '-') + '</code> (' + escaparHtml(d.modelo || '-') + ')\n' +
      '• <b>Dono atual:</b> ' + escaparHtml(d.nome || '-') + '\n' +
      '• <b>Gerencia / Localidade:</b> ' + escaparHtml(d.gerencia || '-') + ' / ' + escaparHtml(d.localidade || '-') + '\n\n' +
      '👤 Digite ou envie um audio com o <b>nome</b> (ou parte do nome) do funcionario destinatario:'
  );
}

function _buscarDestinatarioTroca(chatId, userId, sessao, termoNome) {
  const candidatos = buscarFuncionariosNoDash(termoNome);

  if (!candidatos || candidatos.length === 0) {
    enviarMensagem(
      chatId,
      '🔎 Nenhum funcionario encontrado no <b>DASH</b> com "<code>' + escaparHtml(termoNome) + '</code>".\n' +
        'Tente digitar apenas o primeiro nome ou sobrenome, ou envie /cancelar.'
    );
    return;
  }

  const limite = Math.min(candidatos.length, 10);
  const selecionaveis = candidatos.slice(0, limite);

  sessao.dadosFluxo = sessao.dadosFluxo || {};
  sessao.dadosFluxo.candidatos = selecionaveis;
  sessao.etapa = 'TROCA_ESCOLHER_FUNC';
  _salvarSessao(userId, sessao);

  const botoes = selecionaveis.map(function (c, idx) {
    const rotulo = (c.nome + ' - ' + (c.gerencia || '-') + ' - ' + (c.localidade || '-')).substring(0, 60);
    return [{ text: rotulo, callback_data: 'trc:func:' + idx }];
  });
  botoes.push([{ text: '❌ Cancelar', callback_data: 'fluxo:cancelar' }]);

  const avisoExtra =
    candidatos.length > limite
      ? '\n<i>(Mostrando os ' + limite + ' primeiros resultados de ' + candidatos.length + '. Se nao aparecer, envie /cancelar e digite um nome mais especifico.)</i>'
      : '';

  enviarMensagem(
    chatId,
    '👤 Selecione o <b>funcionario destinatario</b>:' + avisoExtra,
    { inline_keyboard: botoes }
  );
}

/**
 * Trata todos os callbacks inline do Fluxo 2 (prefixo "trc:").
 */
function tratarCallbackTrocaDono(chatId, userId, messageId, data, sessao) {
  sessao.dadosFluxo = sessao.dadosFluxo || {};

  // 1. Selecao do destinatario na desambiguacao
  if (data.indexOf('trc:func:') === 0) {
    const idx = parseInt(data.replace('trc:func:', ''), 10);
    const candidatos = sessao.dadosFluxo.candidatos || [];
    const destinatario = candidatos[idx];

    if (!destinatario) {
      enviarMensagem(chatId, '⚠️ Opcao de funcionario invalida. Envie /cancelar e tente novamente.');
      return;
    }

    const dono = sessao.aparelho.dados;
    const mesmoFuncionario =
      normalizarTexto(dono.nome) === normalizarTexto(destinatario.nome) &&
      normalizarTexto(dono.gerencia || '') === normalizarTexto(destinatario.gerencia || '') &&
      normalizarTexto(dono.localidade || '') === normalizarTexto(destinatario.localidade || '');

    if (mesmoFuncionario) {
      sessao.etapa = 'TROCA_BUSCAR_FUNC';
      delete sessao.dadosFluxo.candidatos;
      _salvarSessao(userId, sessao);

      editarMensagem(
        chatId,
        messageId,
        '⚠️ <b>' + escaparHtml(destinatario.nome) + '</b> ja e o dono atual deste aparelho.\n\n' +
          'Digite ou envie um audio com o nome de outro destinatario (ou /cancelar):'
      );
      return;
    }

    const statusRegional = verificarFuncionarioNaRegional(destinatario);
    if (!statusRegional.encontrado) {
      sessao.etapa = 'TROCA_BUSCAR_FUNC';
      delete sessao.dadosFluxo.candidatos;
      _salvarSessao(userId, sessao);

      editarMensagem(
        chatId,
        messageId,
        '⚠️ O funcionario <b>' + escaparHtml(destinatario.nome) + '</b> aparece no DASH em <b>' +
          escaparHtml(destinatario.localidade) + '</b>, mas nao foi encontrado na planilha regional correspondente.\n\n' +
          'Verifique a sincronizacao das planilhas ou envie outro nome.'
      );
      return;
    }

    sessao.dadosFluxo.destinatario = destinatario;
    sessao.dadosFluxo.statusRegional = statusRegional;
    delete sessao.dadosFluxo.candidatos;

    // Se destinatario ja possui aparelho, pergunta se deseja verificar mais tarde ou continuar
    if (statusRegional.jaPossuiAparelho && statusRegional.aparelhoAtual) {
      sessao.etapa = 'TROCA_CONFLITO_APARELHO';
      _salvarSessao(userId, sessao);

      const ant = statusRegional.aparelhoAtual;
      editarMensagem(
        chatId,
        messageId,
        '⚠️ <b>Atencao: destinatario ja possui aparelho!</b>\n\n' +
          '• <b>Destinatario:</b> ' + escaparHtml(destinatario.nome) + ' (' + escaparHtml(destinatario.localidade) + ')\n' +
          '• <b>Aparelho atual dele:</b> <code>' + escaparHtml(ant.tombamento || '-') + '</code> (' + escaparHtml(ant.modelo || '-') + ')\n\n' +
          'Como deseja prosseguir?',
        {
          inline_keyboard: [
            [{ text: '⏰ Verificar mais tarde', callback_data: 'trc:conf:lembrar' }],
            [{ text: '➡️ Continuar mesmo assim', callback_data: 'trc:conf:continuar' }],
            [{ text: '❌ Cancelar', callback_data: 'fluxo:cancelar' }]
          ]
        }
      );
      return;
    }

    // Nao possui aparelho -> segue direto para o motivo da saida (Dono Atual)
    sessao.etapa = 'TROCA_MOTIVO_SAIDA';
    _salvarSessao(userId, sessao);

    editarMensagem(
      chatId,
      messageId,
      '👤 <b>Destinatario selecionado:</b> ' + escaparHtml(destinatario.nome) + '\n' +
        '• <b>Gerencia:</b> ' + escaparHtml(destinatario.gerencia || '-') + '\n' +
        '• <b>Localidade:</b> ' + escaparHtml(destinatario.localidade || '-') + '\n\n' +
        '✍️ Informe o <b>Motivo da SAIDA/DEVOLUCAO</b> referente a <b>' + escaparHtml(dono.nome || 'Dono Atual') + '</b> (digite ou envie um audio):'
    );
    return;
  }

  // 2A. Conflito de aparelho: verificar mais tarde (agenda lembrete sem alterar planilhas)
  if (data === 'trc:conf:lembrar') {
    if (sessao.etapa !== 'TROCA_CONFLITO_APARELHO') return;
    sessao.etapa = 'TROCA_HORARIO_LEMBRETE';
    _salvarSessao(userId, sessao);

    editarMensagem(
      chatId,
      messageId,
      '⏰ <b>Verificar mais tarde (nenhuma planilha sera alterada)</b>\n\n' +
        'Quando deseja receber o lembrete no Telegram?\n' +
        'Escolha um atalho abaixo ou digite/fale o horario (ex: <code>16:00</code>, <code>amanha 09:00</code>, <code>em 2 horas</code> ou <code>dd/MM/yyyy HH:mm</code>):',
      {
        inline_keyboard: [
          [
            { text: '⏰ Em 2 horas', callback_data: 'trc:lmb:2h' },
            { text: '📅 Amanha 09:00', callback_data: 'trc:lmb:amanha9' }
          ],
          [{ text: '❌ Cancelar', callback_data: 'fluxo:cancelar' }]
        ]
      }
    );
    return;
  }

  // 2B. Conflito de aparelho: continuar mesmo assim
  if (data === 'trc:conf:continuar') {
    if (sessao.etapa !== 'TROCA_CONFLITO_APARELHO') return;
    sessao.etapa = 'TROCA_MOTIVO_SAIDA';
    _salvarSessao(userId, sessao);

    const dono = sessao.aparelho.dados;
    const dest = sessao.dadosFluxo.destinatario;
    editarMensagem(
      chatId,
      messageId,
      '➡️ <b>Continuando troca de dono</b> para ' + escaparHtml(dest.nome) + ' (uma nova linha sera criada abaixo da atual dele).\n\n' +
        '✍️ Informe o <b>Motivo da SAIDA/DEVOLUCAO</b> referente a <b>' + escaparHtml(dono.nome || 'Dono Atual') + '</b> (digite ou envie um audio):'
    );
    return;
  }

  // 3. Atalhos de lembrete do Fluxo 2
  if (data === 'trc:lmb:2h' || data === 'trc:lmb:amanha9') {
    _tratarBotaoLembreteTroca(chatId, userId, messageId, data, sessao);
    return;
  }

  // 4. Confirmacao final da Troca de Dono
  if (data === 'trc:confirmar') {
    _confirmarTrocaDono(chatId, userId, messageId);
  }
}

function _receberMotivoSaidaTroca(chatId, userId, sessao, motivoSaida) {
  sessao.dadosFluxo.motivoSaida = motivoSaida;
  sessao.etapa = 'TROCA_MOTIVO_ENTREGA';
  _salvarSessao(userId, sessao);

  const dest = sessao.dadosFluxo.destinatario;
  enviarMensagem(
    chatId,
    '✅ Motivo da saida registrado.\n\n' +
      '✍️ Agora informe o <b>Motivo da ENTREGA</b> referente a <b>' + escaparHtml(dest.nome) + '</b> (digite ou envie um audio):'
  );
}

function _receberMotivoEntregaTroca(chatId, userId, sessao, motivoEntrega) {
  sessao.dadosFluxo.motivoEntrega = motivoEntrega;
  sessao.etapa = 'TROCA_CONFIRMAR';
  _salvarSessao(userId, sessao);

  const d = sessao.aparelho.dados;
  const dest = sessao.dadosFluxo.destinatario;
  const statusReg = sessao.dadosFluxo.statusRegional || {};

  const acaoDest = statusReg.jaPossuiAparelho
    ? 'Criar nova linha abaixo de <b>' + escaparHtml(dest.nome) + '</b> (ja possui ' +
      escaparHtml((statusReg.aparelhoAtual && statusReg.aparelhoAtual.tombamento) || 'outro aparelho') + ')'
    : 'Preencher aparelho na linha existente de <b>' + escaparHtml(dest.nome) + '</b>';

  const resumo =
    '📋 <b>CONFIRMACAO — TROCA DE DONO</b>\n\n' +
    '• <b>Tombamento:</b> <code>' + escaparHtml(d.tombamento || '-') + '</code>\n' +
    '• <b>Aparelho:</b> ' + escaparHtml(d.equipamento || '-') + ' — ' + escaparHtml(d.modelo || '-') + '\n' +
    '• <b>IMEI:</b> <code>' + escaparHtml(d.imei || '-') + '</code>\n' +
    '• <b>Dono atual (sai):</b> ' + escaparHtml(d.nome || '-') + ' (' + escaparHtml(d.gerencia || '-') + ' / ' + escaparHtml(d.localidade || '-') + ')\n' +
    '• <b>Motivo (saida):</b> ' + escaparHtml(sessao.dadosFluxo.motivoSaida || '-') + '\n' +
    '• <b>Destinatario (recebe):</b> ' + escaparHtml(dest.nome) + ' (' + escaparHtml(dest.gerencia || '-') + ' / ' + escaparHtml(dest.localidade) + ')\n' +
    '• <b>Motivo (entrega):</b> ' + escaparHtml(motivoEntrega) + '\n\n' +
    '• <b>Regional ' + escaparHtml(d.localidade) + ':</b> Limpar apenas os dados do aparelho na linha de ' + escaparHtml(d.nome || '-') + '.\n' +
    '• <b>Regional ' + escaparHtml(dest.localidade) + ':</b> ' + acaoDest + '.\n' +
    '• <b>BASE_REAL &gt; Movimentacoes:</b> Gravar 2 linhas (1ª saida do dono atual, 2ª entrega ao destinatario).\n\n' +
    'Confirma a troca de dono?';

  enviarMensagem(chatId, resumo, {
    inline_keyboard: [
      [
        { text: '✅ Confirmar', callback_data: 'trc:confirmar' },
        { text: '❌ Cancelar', callback_data: 'fluxo:cancelar' }
      ]
    ]
  });
}

function _confirmarTrocaDono(chatId, userId, messageId) {
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(15000)) {
    enviarMensagem(chatId, '⏳ Outra operacao esta em andamento. Aguarde alguns segundos e tente novamente.');
    return;
  }

  try {
    const sessao = _obterSessao(userId);
    if (!sessao || sessao.etapa !== 'TROCA_CONFIRMAR') {
      return;
    }

    sessao.etapa = 'EXECUTANDO';
    _salvarSessao(userId, sessao);

    editarMensagem(chatId, messageId, '⏳ Atualizando planilhas da troca de dono...');

    const resultado = executarTrocaDeDono(sessao.aparelho, sessao.dadosFluxo);
    const d = sessao.aparelho.dados;
    const dest = sessao.dadosFluxo.destinatario;
    _limparSessao(userId);

    const detalheDest = resultado.duplicouLinha
      ? 'Nova linha criada abaixo de <b>' + escaparHtml(dest.nome) + '</b> em <b>' + escaparHtml(resultado.localidadeDestinatario) + '</b>.'
      : 'Aparelho preenchido na linha de <b>' + escaparHtml(dest.nome) + '</b> em <b>' + escaparHtml(resultado.localidadeDestinatario) + '</b>.';

    editarMensagem(
      chatId,
      messageId,
      '✅ <b>Troca de dono concluida com sucesso!</b>\n\n' +
        '• <b>Aparelho:</b> <code>' + escaparHtml(d.tombamento || '-') + '</code> (' + escaparHtml(d.modelo || '-') + ')\n' +
        '• <b>Dono anterior:</b> Campos do aparelho limpos em <b>' + escaparHtml(resultado.localidadeDono) + '</b> (' + escaparHtml(d.nome || '-') + ').\n' +
        '• <b>Destinatario:</b> ' + detalheDest + '\n' +
        '• <b>BASE_REAL &gt; Movimentacoes:</b> 2 linhas registradas (saida + entrega).'
    );
  } catch (erro) {
    Logger.log('Erro ao confirmar troca de dono: ' + erro.message + '\n' + erro.stack);
    _limparSessao(userId);
    enviarMensagem(
      chatId,
      '❌ <b>Falha ao executar troca de dono:</b>\n<code>' + escaparHtml(erro.message) + '</code>'
    );
  } finally {
    lock.releaseLock();
  }
}

function _montarMensagemLembreteTroca(sessao) {
  const d = sessao.aparelho.dados;
  const dest = sessao.dadosFluxo.destinatario;
  const ant = (sessao.dadosFluxo.statusRegional && sessao.dadosFluxo.statusRegional.aparelhoAtual) || {};
  return (
    'Lembrete de Troca de Dono pendente: verificar transferencia do aparelho ' +
    (d.tombamento || d.modelo) +
    ' (atual com ' + (d.nome || '-') + ' / ' + (d.localidade || '-') + ') para ' +
    dest.nome + ' (' + dest.localidade + '), que ja possui o aparelho ' +
    (ant.tombamento || ant.modelo || 'sem tombo') + '.'
  );
}

function _montarPayloadLembreteTroca(sessao) {
  const d = sessao.aparelho.dados;
  const dest = sessao.dadosFluxo.destinatario;
  return {
    tipo: 'RETOMAR_TROCA_DONO',
    tombamento: d.tombamento || '',
    imei: d.imei || '',
    destinatario: {
      nome: dest.nome || '',
      gerencia: dest.gerencia || '',
      localidade: dest.localidade || ''
    }
  };
}

function _tratarBotaoLembreteTroca(chatId, userId, messageId, data, sessao) {
  if (sessao.etapa !== 'TROCA_HORARIO_LEMBRETE') return;

  var dataAlvo;
  if (data === 'trc:lmb:2h') {
    dataAlvo = new Date(new Date().getTime() + 2 * 60 * 60 * 1000);
  } else {
    const amanha = new Date(new Date().getTime() + 24 * 60 * 60 * 1000);
    const dataIso = Utilities.formatDate(amanha, CONFIG.TIMEZONE, 'yyyy-MM-dd');
    dataAlvo = new Date(dataIso + 'T09:00:00-03:00');
  }

  const msgLembrete = _montarMensagemLembreteTroca(sessao);
  const payload = _montarPayloadLembreteTroca(sessao);
  registrarLembrete(chatId, userId, dataAlvo, msgLembrete, payload);
  _limparSessao(userId);

  const dataFormatada = Utilities.formatDate(dataAlvo, CONFIG.TIMEZONE, 'dd/MM/yyyy HH:mm');
  editarMensagem(
    chatId,
    messageId,
    '⏰ <b>Lembrete agendado com sucesso!</b>\n\n' +
      '• <b>Para:</b> ' + escaparHtml(dataFormatada) + '\n' +
      '• <b>Aviso:</b> ' + escaparHtml(msgLembrete) + '\n\n' +
      '<i>Nenhuma planilha foi alterada. Quando o lembrete disparar, ele vira com o botao "▶️ Retomar Troca de Dono" para voce concluir de onde parou.</i>'
  );
}

function _receberHorarioLembreteTroca(chatId, userId, sessao, texto) {
  const dataAlvo = _interpretarDataHoraLembrete(texto);
  if (!dataAlvo) {
    enviarMensagem(
      chatId,
      '⚠️ Nao consegui entender a data/horario.\n' +
        'Use <code>dd/MM/yyyy HH:mm</code> (ex: <code>15/12/2026 14:30</code>), <code>HH:mm</code> (ex: <code>16:00</code>), ' +
        '<code>amanha 09:00</code> ou <code>em 2 horas</code>, ou clique em um dos botoes acima.'
    );
    return;
  }

  const msgLembrete = _montarMensagemLembreteTroca(sessao);
  const payload = _montarPayloadLembreteTroca(sessao);
  registrarLembrete(chatId, userId, dataAlvo, msgLembrete, payload);
  _limparSessao(userId);

  const dataFormatada = Utilities.formatDate(dataAlvo, CONFIG.TIMEZONE, 'dd/MM/yyyy HH:mm');
  enviarMensagem(
    chatId,
    '⏰ <b>Lembrete agendado com sucesso!</b>\n\n' +
      '• <b>Para:</b> ' + escaparHtml(dataFormatada) + '\n' +
      '• <b>Aviso:</b> ' + escaparHtml(msgLembrete) + '\n\n' +
      '<i>Nenhuma planilha foi alterada. Quando o lembrete disparar, ele vira com o botao "▶️ Retomar Troca de Dono" para voce concluir de onde parou.</i>'
  );
}

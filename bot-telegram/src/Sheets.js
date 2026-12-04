/**
 * Sheets.js
 * Camada deterministica de leitura e escrita no Google Sheets.
 * Sempre usa mapeamento dinamico de cabecalhos (nunca indices numericos fixos).
 */

/**
 * Mapeia a linha de cabecalho para um dicionario { nomeNormalizado: indiceZeroBased }.
 * @param {Array<*>} linhaCabecalho
 * @returns {Object<string, number>}
 */
function mapearCabecalhos(linhaCabecalho) {
  const mapa = {};
  for (var i = 0; i < linhaCabecalho.length; i++) {
    const chave = normalizarTexto(linhaCabecalho[i]);
    if (chave && mapa[chave] === undefined) {
      mapa[chave] = i;
    }
  }
  return mapa;
}

/**
 * Busca o valor de uma celula usando uma lista de nomes possiveis de coluna (aliases).
 * @param {Array<*>} linha
 * @param {Object<string, number>} mapaCabecalhos
 * @param {string[]} aliases
 * @returns {string}
 */
function obterValorColuna(linha, mapaCabecalhos, aliases) {
  for (var i = 0; i < aliases.length; i++) {
    const chave = normalizarTexto(aliases[i]);
    const idx = mapaCabecalhos[chave];
    if (idx !== undefined && linha[idx] !== undefined && linha[idx] !== null) {
      return String(linha[idx]).trim();
    }
  }
  return '';
}

/**
 * Pesquisa um aparelho por Tombamento, IMEI ou IMEI 2 no DASH (somente leitura)
 * e, caso nao encontre, em BASE_REAL > Estoque.
 *
 * @param {string} termoBusca
 * @returns {Object}
 */
function buscarAparelho(termoBusca) {
  const alvoNorm = normalizarIdentificador(termoBusca);
  if (!alvoNorm) {
    return { encontrado: false, termo: termoBusca };
  }

  // 1. Buscar primeiro no DASH (aparelhos em posse de funcionarios)
  const resultadoDash = _buscarNoDash(alvoNorm);
  if (resultadoDash) {
    return resultadoDash;
  }

  // 2. Se nao estiver no DASH, buscar em BASE_REAL > Estoque
  const resultadoEstoque = _buscarNoEstoque(alvoNorm);
  if (resultadoEstoque) {
    return resultadoEstoque;
  }

  return { encontrado: false, termo: termoBusca };
}

/**
 * Busca interna no DASH (somente leitura).
 * @param {string} alvoNorm
 * @returns {Object|null}
 */
function _buscarNoDash(alvoNorm) {
  const ssDash = SpreadsheetApp.openById(getRequiredProperty('SHEET_ID_DASH'));
  const abaDash = ssDash.getSheetByName(CONFIG.ABAS.DASH_PRINCIPAL) || ssDash.getSheets()[0];
  const valores = abaDash.getDataRange().getValues();
  if (valores.length < 2) return null;

  const mapa = mapearCabecalhos(valores[0]);

  for (var i = 1; i < valores.length; i++) {
    const linha = valores[i];
    const tombamento = obterValorColuna(linha, mapa, ['Tombamento', 'Tombo/Registro', 'Tombo']);
    const imei = obterValorColuna(linha, mapa, ['IMEI', 'Imei/Serie', 'IMEI 1']);
    const imei2 = obterValorColuna(linha, mapa, ['IMEI 2', 'Imei 2', 'IMEI2']);

    if (
      correspondeTombamento(tombamento, alvoNorm) ||
      normalizarIdentificador(imei) === alvoNorm ||
      normalizarIdentificador(imei2) === alvoNorm
    ) {
      return {
        encontrado: true,
        origem: 'DASH',
        rowIndex: i + 1,
        dados: {
          localidade: obterValorColuna(linha, mapa, ['Localidade', 'Planilha', 'Estado', 'Região']),
          contrato: obterValorColuna(linha, mapa, ['Contrato']),
          funcao: obterValorColuna(linha, mapa, ['Função', 'Funcao']),
          regiao: obterValorColuna(linha, mapa, ['Região', 'Regiao']),
          gerencia: obterValorColuna(linha, mapa, ['Gerência', 'Gerencia']),
          nome: obterValorColuna(linha, mapa, ['Nome', 'Funcionário', 'Funcionario']),
          equipamento: obterValorColuna(linha, mapa, ['Equipamento']),
          modelo: obterValorColuna(linha, mapa, ['Modelo']),
          imei: imei,
          imei2: imei2,
          tombamento: tombamento
        }
      };
    }
  }

  return null;
}

/**
 * Busca interna em BASE_REAL > Estoque.
 * @param {string} alvoNorm
 * @returns {Object|null}
 */
function _buscarNoEstoque(alvoNorm) {
  const ssBase = SpreadsheetApp.openById(getRequiredProperty('SHEET_ID_BASE_REAL'));
  const abaEstoque = ssBase.getSheetByName(CONFIG.ABAS.ESTOQUE);
  if (!abaEstoque) {
    throw new Error('Aba "' + CONFIG.ABAS.ESTOQUE + '" nao encontrada na planilha BASE_REAL.');
  }

  const valores = abaEstoque.getDataRange().getValues();
  if (valores.length < 2) return null;

  const mapa = mapearCabecalhos(valores[0]);

  for (var i = 1; i < valores.length; i++) {
    const linha = valores[i];
    const tombamento = obterValorColuna(linha, mapa, ['Tombamento', 'Tombo/Registro', 'Tombo']);
    const imei = obterValorColuna(linha, mapa, ['Imei/Serie', 'IMEI', 'IMEI 1']);
    const imei2 = obterValorColuna(linha, mapa, ['Imei 2', 'IMEI 2', 'IMEI2']);

    if (
      correspondeTombamento(tombamento, alvoNorm) ||
      normalizarIdentificador(imei) === alvoNorm ||
      normalizarIdentificador(imei2) === alvoNorm
    ) {
      return {
        encontrado: true,
        origem: 'ESTOQUE',
        rowIndex: i + 1,
        dados: {
          local: obterValorColuna(linha, mapa, ['Local']),
          status: obterValorColuna(linha, mapa, ['Status']),
          equipamento: obterValorColuna(linha, mapa, ['Equipamento']),
          modelo: obterValorColuna(linha, mapa, ['Modelo']),
          imei: imei,
          imei2: imei2,
          tombamento: tombamento,
          situacao: obterValorColuna(linha, mapa, ['Situação', 'Situacao'])
        }
      };
    }
  }

  return null;
}

/**
 * Retorna o indice 0-based da primeira coluna encontrada para uma lista de aliases.
 * @param {Object<string, number>} mapaCabecalhos
 * @param {string[]} aliases
 * @returns {number} -1 se nao encontrada
 */
function encontrarIndiceColuna(mapaCabecalhos, aliases) {
  for (var i = 0; i < aliases.length; i++) {
    const chave = normalizarTexto(aliases[i]);
    if (mapaCabecalhos[chave] !== undefined) {
      return mapaCabecalhos[chave];
    }
  }
  return -1;
}

/**
 * Monta uma linha (array) no tamanho exato do cabecalho da aba, preenchendo
 * cada campo dinamicamente pelo nome normalizado da coluna.
 * @param {Array<*>} linhaCabecalho
 * @param {Array<{aliases: string[], valor: *}>} campos
 * @returns {Array<*>}
 */
function montarLinhaPorCabecalhos(linhaCabecalho, campos) {
  const mapa = mapearCabecalhos(linhaCabecalho);
  const novaLinha = new Array(linhaCabecalho.length);
  for (var c = 0; c < novaLinha.length; c++) {
    novaLinha[c] = '';
  }

  for (var i = 0; i < campos.length; i++) {
    const idx = encontrarIndiceColuna(mapa, campos[i].aliases);
    if (idx !== -1) {
      novaLinha[idx] = campos[i].valor !== undefined && campos[i].valor !== null ? campos[i].valor : '';
    }
  }
  return novaLinha;
}

/**
 * Formata a data e hora atual no padrao brasileiro (dd/MM/yyyy, HH:mm) usando o fuso configurado.
 * @returns {string}
 */
function _formatarDataHoje() {
  return Utilities.formatDate(new Date(), CONFIG.TIMEZONE, 'dd/MM/yyyy, HH:mm');
}

/**
 * Abre uma aba especifica da planilha BASE_REAL.
 * @param {string} nomeAba
 * @returns {GoogleAppsScript.Spreadsheet.Sheet}
 */
function _abrirAbaBaseReal(nomeAba) {
  const ssBase = SpreadsheetApp.openById(getRequiredProperty('SHEET_ID_BASE_REAL'));
  const aba = ssBase.getSheetByName(nomeAba);
  if (!aba) {
    throw new Error('Aba "' + nomeAba + '" nao encontrada na planilha BASE_REAL.');
  }
  return aba;
}

/**
 * Abre a aba principal de uma planilha regional a partir do nome da localidade.
 * @param {string} localidade
 * @returns {GoogleAppsScript.Spreadsheet.Sheet}
 */
function _abrirAbaRegional(localidade) {
  const ssReg = SpreadsheetApp.openById(getSheetIdPorLocalidade(localidade));
  return ssReg.getSheetByName(CONFIG.ABAS.REGIONAL_PADRAO) || ssReg.getSheets()[0];
}

/**
 * Localiza o indice 0-based (dentro da matriz de valores) da linha de um aparelho
 * usando Tombamento, IMEI ou IMEI 2.
 * @param {Array<Array<*>>} valores
 * @param {Object<string, number>} mapa
 * @param {{tombamento?: string, imei?: string, imei2?: string}} dadosAparelho
 * @returns {number} indice 0-based em valores, ou -1
 */
function _localizarIndiceLinhaAparelho(valores, mapa, dadosAparelho) {
  const alvoTombo = normalizarIdentificador(dadosAparelho.tombamento);
  const alvoImei = normalizarIdentificador(dadosAparelho.imei);
  const alvoImei2 = normalizarIdentificador(dadosAparelho.imei2);

  for (var i = 1; i < valores.length; i++) {
    const linha = valores[i];
    const tombamento = obterValorColuna(linha, mapa, ['Tombamento', 'Tombo/Registro', 'Tombo']);
    const imei = obterValorColuna(linha, mapa, ['IMEI', 'Imei/Serie', 'IMEI 1']);
    const imei2 = obterValorColuna(linha, mapa, ['IMEI 2', 'Imei 2', 'IMEI2']);

    if (alvoTombo && correspondeTombamento(tombamento, alvoTombo)) {
      return i;
    }
    if (alvoImei && (normalizarIdentificador(imei) === alvoImei || normalizarIdentificador(imei2) === alvoImei)) {
      return i;
    }
    if (alvoImei2 && (normalizarIdentificador(imei) === alvoImei2 || normalizarIdentificador(imei2) === alvoImei2)) {
      return i;
    }
  }
  return -1;
}

/**
 * Verifica se o nome de uma linha representa um texto especial (nao e um funcionario real).
 * @param {string} nome
 * @returns {boolean}
 */
function _isNomeEspecial(nome) {
  const norm = normalizarTexto(nome);
  if (!norm) return true;
  return (
    norm === normalizarTexto(CONFIG.TEXTOS_ESPECIAIS.APARELHO_NA_GERENCIA) ||
    norm === normalizarTexto(CONFIG.TEXTOS_ESPECIAIS.APARELHO_QUEBRADO_NA_GERENCIA) ||
    norm === normalizarTexto(CONFIG.TEXTOS_ESPECIAIS.VERIFICAR_DEPOIS)
  );
}

/**
 * Busca funcionarios no DASH (somente leitura) pelo nome ou parte do nome
 * para desambiguacao por botoes inline.
 * Nao retorna CPF nem Telefone para manter privacidade e sessao enxuta.
 *
 * @param {string} termoNome
 * @returns {Array<{nome: string, localidade: string, gerencia: string, regiao: string, contrato: string, funcao: string}>}
 */
function buscarFuncionariosNoDash(termoNome) {
  const termoNorm = normalizarTexto(termoNome);
  if (!termoNorm) return [];

  const ssDash = SpreadsheetApp.openById(getRequiredProperty('SHEET_ID_DASH'));
  const abaDash = ssDash.getSheetByName(CONFIG.ABAS.DASH_PRINCIPAL) || ssDash.getSheets()[0];
  const valores = abaDash.getDataRange().getValues();
  if (valores.length < 2) return [];

  const mapa = mapearCabecalhos(valores[0]);
  const vistos = {};
  const resultados = [];

  for (var i = 1; i < valores.length; i++) {
    const linha = valores[i];
    const nome = obterValorColuna(linha, mapa, ['Nome', 'Funcionário', 'Funcionario']);
    if (_isNomeEspecial(nome)) continue;

    if (normalizarTexto(nome).indexOf(termoNorm) !== -1) {
      const localidade = obterValorColuna(linha, mapa, ['Localidade', 'Planilha', 'Estado', 'Região']);
      const gerencia = obterValorColuna(linha, mapa, ['Gerência', 'Gerencia']);
      const chaveUnica =
        normalizarTexto(nome) + '|' + normalizarTexto(gerencia) + '|' + normalizarTexto(localidade);

      if (!vistos[chaveUnica]) {
        vistos[chaveUnica] = true;
        resultados.push({
          nome: nome,
          localidade: localidade,
          gerencia: gerencia,
          regiao: obterValorColuna(linha, mapa, ['Região', 'Regiao']),
          contrato: obterValorColuna(linha, mapa, ['Contrato']),
          funcao: obterValorColuna(linha, mapa, ['Função', 'Funcao'])
        });
      }
    }
  }

  return resultados;
}

/**
 * Localiza a linha de um funcionario na matriz de valores de uma planilha regional
 * e verifica se ele ja possui algum aparelho atrelado.
 * Caso possua mais de uma linha, prioriza uma linha sem aparelho; se todas tiverem aparelho,
 * retorna a primeira linha encontrada com jaPossuiAparelho = true.
 *
 * @param {Array<Array<*>>} valores
 * @param {Object<string, number>} mapa
 * @param {{nome: string, gerencia?: string}} destinatario
 * @returns {Object}
 */
function _localizarFuncionarioNaMatriz(valores, mapa, destinatario) {
  const nomeAlvo = normalizarTexto(destinatario.nome);
  const gerenciaAlvo = normalizarTexto(destinatario.gerencia || '');
  var melhorComAparelho = null;
  var melhorSemAparelho = null;

  for (var i = 1; i < valores.length; i++) {
    const linha = valores[i];
    const nomeLinha = obterValorColuna(linha, mapa, ['Nome', 'Funcionário', 'Funcionario']);
    if (normalizarTexto(nomeLinha) !== nomeAlvo) continue;

    const gerenciaLinha = obterValorColuna(linha, mapa, ['Gerência', 'Gerencia']);
    const bateGerencia = !gerenciaAlvo || normalizarTexto(gerenciaLinha) === gerenciaAlvo;

    const equipamento = obterValorColuna(linha, mapa, ['Equipamento']);
    const modelo = obterValorColuna(linha, mapa, ['Modelo']);
    const imei = obterValorColuna(linha, mapa, ['IMEI', 'Imei/Serie', 'IMEI 1']);
    const imei2 = obterValorColuna(linha, mapa, ['IMEI 2', 'Imei 2', 'IMEI2']);
    const tombamento = obterValorColuna(linha, mapa, ['Tombamento', 'Tombo/Registro', 'Tombo']);

    const temAparelho = Boolean(equipamento || modelo || imei || imei2 || tombamento);
    const registro = {
      encontrado: true,
      rowIndex: i + 1,
      arrayIndex: i,
      bateGerencia: bateGerencia,
      jaPossuiAparelho: temAparelho,
      aparelhoAtual: temAparelho
        ? {
            equipamento: equipamento,
            modelo: modelo,
            imei: imei,
            imei2: imei2,
            tombamento: tombamento
          }
        : null
    };

    if (!temAparelho) {
      if (!melhorSemAparelho || (bateGerencia && !melhorSemAparelho.bateGerencia)) {
        melhorSemAparelho = registro;
      }
    } else {
      if (!melhorComAparelho || (bateGerencia && !melhorComAparelho.bateGerencia)) {
        melhorComAparelho = registro;
      }
    }
  }

  return melhorSemAparelho || melhorComAparelho || { encontrado: false, jaPossuiAparelho: false };
}

/**
 * Consulta na planilha da localidade do destinatario se ele existe e se ja possui aparelho atrelado.
 * @param {{nome: string, localidade: string, gerencia?: string}} destinatario
 * @returns {Object}
 */
function verificarFuncionarioNaRegional(destinatario) {
  const abaReg = _abrirAbaRegional(destinatario.localidade);
  const valores = abaReg.getDataRange().getValues();
  if (valores.length < 2) {
    return { encontrado: false, jaPossuiAparelho: false };
  }
  const mapa = mapearCabecalhos(valores[0]);
  return _localizarFuncionarioNaMatriz(valores, mapa, destinatario);
}

/**
 * Insere um registro em BASE_REAL > Movimentacoes usando mapeamento dinamico de cabecalhos.
 * @param {{modelo: string, imei: string, imei2: string, tombamento: string, motivo: string, funcionario: string, gerencia: string, ondeEsta: string, data?: string}} dadosMov
 */
function registrarMovimentacao(dadosMov) {
  const abaMov = _abrirAbaBaseReal(CONFIG.ABAS.MOVIMENTACOES);
  const cabecalho = abaMov.getRange(1, 1, 1, abaMov.getLastColumn()).getValues()[0];

  const novaLinha = montarLinhaPorCabecalhos(cabecalho, [
    { aliases: ['Modelo'], valor: dadosMov.modelo || '' },
    { aliases: ['IMEI', 'Imei/Serie', 'IMEI 1'], valor: dadosMov.imei || '' },
    { aliases: ['IMEI 2', 'Imei 2', 'IMEI2'], valor: dadosMov.imei2 || '' },
    { aliases: ['Tombo/Registro', 'Tombamento', 'Tombo'], valor: dadosMov.tombamento || '' },
    { aliases: ['Motivo'], valor: dadosMov.motivo || '' },
    { aliases: ['Funcionário', 'Funcionario', 'Nome'], valor: dadosMov.funcionario || '' },
    { aliases: ['Gerência', 'Gerencia'], valor: dadosMov.gerencia || '' },
    { aliases: ['Onde está o equipamento', 'Onde esta o equipamento'], valor: dadosMov.ondeEsta || '' },
    { aliases: ['Data'], valor: dadosMov.data || _formatarDataHoje() }
  ]);

  abaMov.appendRow(novaLinha);
}

/**
 * Copia uma linha do DASH para BASE_REAL > Desligados preservando todas as colunas
 * com mapeamento dinamico de cabecalhos.
 * @param {Array<*>} cabecalhoDash
 * @param {Array<*>} linhaDash
 */
function _copiarLinhaParaDesligados(cabecalhoDash, linhaDash) {
  const abaDesl = _abrirAbaBaseReal(CONFIG.ABAS.DESLIGADOS);
  const lastCol = abaDesl.getLastColumn();

  // Caso a aba Desligados esteja vazia sem cabecalho, replica o cabecalho do DASH
  if (abaDesl.getLastRow() === 0 || lastCol === 0) {
    abaDesl.appendRow(cabecalhoDash);
    abaDesl.appendRow(linhaDash);
    return;
  }

  const cabecalhoDesl = abaDesl.getRange(1, 1, 1, lastCol).getValues()[0];
  const mapaDash = mapearCabecalhos(cabecalhoDash);
  const novaLinha = new Array(cabecalhoDesl.length);

  for (var i = 0; i < cabecalhoDesl.length; i++) {
    const chave = normalizarTexto(cabecalhoDesl[i]);
    const idxDash = mapaDash[chave];
    novaLinha[i] = idxDash !== undefined ? linhaDash[idxDash] : '';
  }

  abaDesl.appendRow(novaLinha);
}

/**
 * FLUXO 1 � DESLIGAMENTO (execucao deterministica apos confirmacao explicita).
 *
 * 1. Re-localiza a linha no DASH e na planilha regional (fail-fast antes de escrever).
 * 2. Copia a linha inteira do DASH para BASE_REAL > Desligados.
 * 3. Registra a movimentacao em BASE_REAL > Movimentacoes.
 * 4. Se fica na gerencia: altera apenas a coluna Nome na planilha regional.
 *    Se volta para estoque TI: insere linha em BASE_REAL > Estoque e apaga a linha na regional.
 *
 * @param {Object} aparelho Resultado do Passo 0 (origem === 'DASH')
 * @param {Object} dadosFluxo { destino: 'GERENCIA'|'ESTOQUE', estadoGerencia?, localEstoque?, statusEstoque?, situacaoEstoque?, motivo }
 * @returns {Object} Resumo da execucao
 */
function executarDesligamento(aparelho, dadosFluxo) {
  const d = aparelho.dados;
  if (!d.localidade) {
    throw new Error('Localidade do aparelho nao informada no DASH.');
  }

  // 1. Validacao previa (fail-fast): localizar no DASH e na planilha regional
  const ssDash = SpreadsheetApp.openById(getRequiredProperty('SHEET_ID_DASH'));
  const abaDash = ssDash.getSheetByName(CONFIG.ABAS.DASH_PRINCIPAL) || ssDash.getSheets()[0];
  const valoresDash = abaDash.getDataRange().getValues();
  const mapaDash = mapearCabecalhos(valoresDash[0]);
  const idxDash = _localizarIndiceLinhaAparelho(valoresDash, mapaDash, d);

  if (idxDash === -1) {
    throw new Error('Aparelho nao encontrado mais no DASH. Verifique se ja foi movimentado.');
  }

  const abaRegional = _abrirAbaRegional(d.localidade);
  const valoresReg = abaRegional.getDataRange().getValues();
  const mapaReg = mapearCabecalhos(valoresReg[0]);
  const idxReg = _localizarIndiceLinhaAparelho(valoresReg, mapaReg, d);

  if (idxReg === -1) {
    throw new Error(
      'Aparelho nao encontrado na planilha regional "' + d.localidade + '". Nenhuma planilha foi alterada.'
    );
  }

  const colNomeReg = encontrarIndiceColuna(mapaReg, ['Nome', 'Funcionário', 'Funcionario']);
  if (dadosFluxo.destino === 'GERENCIA' && colNomeReg === -1) {
    throw new Error('Coluna "Nome" nao encontrada na planilha regional "' + d.localidade + '".');
  }

  // 2. Copiar linha inteira do DASH para BASE_REAL > Desligados
  _copiarLinhaParaDesligados(valoresDash[0], valoresDash[idxDash]);

  // 3. Inserir registro em BASE_REAL > Movimentacoes
  const ondeEsta =
    dadosFluxo.destino === 'GERENCIA'
      ? d.gerencia || 'Gerência'
      : 'Estoque TI - ' + (dadosFluxo.localEstoque || '');

  registrarMovimentacao({
    modelo: d.modelo,
    imei: d.imei,
    imei2: d.imei2,
    tombamento: d.tombamento,
    motivo: dadosFluxo.motivo,
    funcionario: d.nome,
    gerencia: d.gerencia,
    ondeEsta: ondeEsta
  });

  // 4. Atualizar planilha regional (e Estoque, se aplicavel)
  const rowIndexReg = idxReg + 1;

  if (dadosFluxo.destino === 'GERENCIA') {
    const novoNome =
      dadosFluxo.estadoGerencia === 'QUEBRADO'
        ? CONFIG.TEXTOS_ESPECIAIS.APARELHO_QUEBRADO_NA_GERENCIA
        : CONFIG.TEXTOS_ESPECIAIS.APARELHO_NA_GERENCIA;

    abaRegional.getRange(rowIndexReg, colNomeReg + 1).setValue(novoNome);

    return {
      destino: 'GERENCIA',
      novoNomeRegional: novoNome,
      localidade: d.localidade
    };
  }

  // Destino: ESTOQUE TI
  const abaEstoque = _abrirAbaBaseReal(CONFIG.ABAS.ESTOQUE);
  const cabecalhoEstoque = abaEstoque.getRange(1, 1, 1, abaEstoque.getLastColumn()).getValues()[0];
  const novaLinhaEstoque = montarLinhaPorCabecalhos(cabecalhoEstoque, [
    { aliases: ['Local'], valor: dadosFluxo.localEstoque },
    { aliases: ['Status'], valor: dadosFluxo.statusEstoque },
    { aliases: ['Equipamento'], valor: d.equipamento },
    { aliases: ['Modelo'], valor: d.modelo },
    { aliases: ['Imei/Serie', 'IMEI', 'IMEI 1'], valor: d.imei },
    { aliases: ['Imei 2', 'IMEI 2', 'IMEI2'], valor: d.imei2 },
    { aliases: ['Tombamento', 'Tombo/Registro', 'Tombo'], valor: d.tombamento },
    { aliases: ['Situação', 'Situacao'], valor: dadosFluxo.situacaoEstoque }
  ]);

  abaEstoque.appendRow(novaLinhaEstoque);
  abaRegional.deleteRow(rowIndexReg);

  return {
    destino: 'ESTOQUE',
    localEstoque: dadosFluxo.localEstoque,
    statusEstoque: dadosFluxo.statusEstoque,
    localidade: d.localidade
  };
}

/**
 * FLUXO 3 � ENTREGA DE ESTOQUE PARA FUNCIONARIO (execucao deterministica apos confirmacao).
 *
 * 1. Re-localiza o aparelho em BASE_REAL > Estoque e o funcionario na planilha regional.
 * 2. Atualiza a planilha da localidade do destinatario:
 *    - Se nao tinha aparelho: preenche os dados do aparelho na linha existente.
 *    - Se ja tinha aparelho: duplica a linha logo abaixo com o aparelho novo para o funcionario
 *      e altera a coluna Nome da linha do aparelho antigo para "(verificar depois)".
 * 3. Insere registro em BASE_REAL > Movimentacoes.
 * 4. Apaga a linha do aparelho em BASE_REAL > Estoque.
 *
 * @param {Object} aparelho Resultado do Passo 0 (origem === 'ESTOQUE')
 * @param {Object} dadosFluxo { destinatario, motivo }
 * @returns {Object} Resumo da execucao (incluindo se duplicou linha e dados do aparelho antigo)
 */
function executarEntregaEstoque(aparelho, dadosFluxo) {
  const e = aparelho.dados;
  const dest = dadosFluxo.destinatario;

  if (!dest || !dest.localidade || !dest.nome) {
    throw new Error('Dados do destinatario incompletos para entrega de estoque.');
  }

  // 1. Validacao previa (fail-fast): re-localizar no Estoque e na Regional
  const abaEstoque = _abrirAbaBaseReal(CONFIG.ABAS.ESTOQUE);
  const valoresEst = abaEstoque.getDataRange().getValues();
  const mapaEst = mapearCabecalhos(valoresEst[0]);
  const idxEst = _localizarIndiceLinhaAparelho(valoresEst, mapaEst, e);

  if (idxEst === -1) {
    throw new Error('Aparelho nao encontrado mais no Estoque. Verifique se ja foi entregue.');
  }

  const abaRegional = _abrirAbaRegional(dest.localidade);
  const valoresReg = abaRegional.getDataRange().getValues();
  if (valoresReg.length < 2) {
    throw new Error('Planilha regional "' + dest.localidade + '" esta vazia.');
  }

  const mapaReg = mapearCabecalhos(valoresReg[0]);
  const statusFunc = _localizarFuncionarioNaMatriz(valoresReg, mapaReg, dest);

  if (!statusFunc.encontrado) {
    throw new Error(
      'Funcionario "' + dest.nome + '" nao encontrado na planilha regional "' + dest.localidade + '".'
    );
  }

  const colNome = encontrarIndiceColuna(mapaReg, ['Nome', 'Funcionário', 'Funcionario']);
  const colEquip = encontrarIndiceColuna(mapaReg, ['Equipamento']);
  const colModelo = encontrarIndiceColuna(mapaReg, ['Modelo']);
  const colImei = encontrarIndiceColuna(mapaReg, ['IMEI', 'Imei/Serie', 'IMEI 1']);
  const colImei2 = encontrarIndiceColuna(mapaReg, ['IMEI 2', 'Imei 2', 'IMEI2']);
  const colTombo = encontrarIndiceColuna(mapaReg, ['Tombamento', 'Tombo/Registro', 'Tombo']);

  if (colNome === -1 || colTombo === -1) {
    throw new Error('Colunas obrigatorias (Nome/Tombamento) nao encontradas na planilha "' + dest.localidade + '".');
  }

  // 2. Atualizar a planilha da localidade do Destinatario
  const rowIndexFunc = statusFunc.rowIndex;

  if (!statusFunc.jaPossuiAparelho) {
    // Preenche apenas as colunas do aparelho na linha existente do funcionario
    if (colEquip !== -1) abaRegional.getRange(rowIndexFunc, colEquip + 1).setValue(e.equipamento || '');
    if (colModelo !== -1) abaRegional.getRange(rowIndexFunc, colModelo + 1).setValue(e.modelo || '');
    if (colImei !== -1) abaRegional.getRange(rowIndexFunc, colImei + 1).setValue(e.imei || '');
    if (colImei2 !== -1) abaRegional.getRange(rowIndexFunc, colImei2 + 1).setValue(e.imei2 || '');
    abaRegional.getRange(rowIndexFunc, colTombo + 1).setValue(e.tombamento || '');
  } else {
    // Duplica a linha inteira logo abaixo com o aparelho novo para o funcionario
    const linhaOriginal = valoresReg[statusFunc.arrayIndex].slice();
    const linhaNova = linhaOriginal.slice();

    if (colEquip !== -1) linhaNova[colEquip] = e.equipamento || '';
    if (colModelo !== -1) linhaNova[colModelo] = e.modelo || '';
    if (colImei !== -1) linhaNova[colImei] = e.imei || '';
    if (colImei2 !== -1) linhaNova[colImei2] = e.imei2 || '';
    linhaNova[colTombo] = e.tombamento || '';

    abaRegional.insertRowAfter(rowIndexFunc);
    abaRegional.getRange(rowIndexFunc + 1, 1, 1, linhaNova.length).setValues([linhaNova]);

    // Na linha do aparelho antigo, limpa a coluna Nome e preenche com "(verificar depois)"
    abaRegional.getRange(rowIndexFunc, colNome + 1).setValue(CONFIG.TEXTOS_ESPECIAIS.VERIFICAR_DEPOIS);
  }

  // 3. Inserir registro em BASE_REAL > Movimentacoes
  registrarMovimentacao({
    modelo: e.modelo,
    imei: e.imei,
    imei2: e.imei2,
    tombamento: e.tombamento,
    motivo: dadosFluxo.motivo,
    funcionario: dest.nome,
    gerencia: dest.gerencia,
    ondeEsta: dest.gerencia || dest.localidade
  });

  // 4. Apagar a linha do aparelho em BASE_REAL > Estoque
  abaEstoque.deleteRow(idxEst + 1);

  return {
    duplicouLinha: statusFunc.jaPossuiAparelho,
    aparelhoAntigo: statusFunc.aparelhoAtual,
    localidade: dest.localidade
  };
}

/**
 * Grava um lembrete na aba oculta _Bot_Lembretes de BASE_REAL.
 * @param {number|string} chatId
 * @param {number|string} userId
 * @param {Date} agendadoParaDate
 * @param {string} mensagem
 * @returns {string} ID gerado para o lembrete
 */
function registrarLembrete(chatId, userId, agendadoParaDate, mensagem) {
  const ssBase = SpreadsheetApp.openById(getRequiredProperty('SHEET_ID_BASE_REAL'));
  var aba = ssBase.getSheetByName(CONFIG.ABAS.LEMBRETES);

  if (!aba) {
    aba = ssBase.insertSheet(CONFIG.ABAS.LEMBRETES);
    aba.getRange(1, 1, 1, 7).setValues([
      ['ID', 'ChatId', 'UserId', 'AgendadoParaISO', 'Mensagem', 'Status', 'CriadoEmISO']
    ]);
    aba.hideSheet();
  }

  const cabecalho = aba.getRange(1, 1, 1, aba.getLastColumn()).getValues()[0];
  const id = 'LMB-' + Utilities.formatDate(new Date(), CONFIG.TIMEZONE, 'yyyyMMddHHmmss') + '-' + Math.floor(Math.random() * 1000);

  const novaLinha = montarLinhaPorCabecalhos(cabecalho, [
    { aliases: ['ID'], valor: id },
    { aliases: ['ChatId'], valor: String(chatId) },
    { aliases: ['UserId'], valor: String(userId) },
    { aliases: ['AgendadoParaISO'], valor: agendadoParaDate.toISOString() },
    { aliases: ['Mensagem'], valor: mensagem },
    { aliases: ['Status'], valor: 'PENDENTE' },
    { aliases: ['CriadoEmISO'], valor: new Date().toISOString() }
  ]);

  aba.appendRow(novaLinha);
  return id;
}

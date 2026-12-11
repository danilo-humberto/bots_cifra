/**
 * SandboxSetup.js
 * Gera automaticamente as 7 planilhas de teste (Sandbox) no Google Drive
 * com cabecalhos padronizados e dados ficticios realistas, salvando todos
 * os IDs nas ScriptProperties do projeto.
 */

const SANDBOX_HEADERS = {
  REGIONAL: [
    'Contrato',
    'Função',
    'Região',
    'Gerência',
    'Nome',
    'CPF',
    'Telefone',
    'Equipamento',
    'Modelo',
    'IMEI',
    'IMEI 2',
    'Tombamento'
  ],
  DASH: [
    'Localidade',
    'Contrato',
    'Função',
    'Região',
    'Gerência',
    'Nome',
    'CPF',
    'Telefone',
    'Equipamento',
    'Modelo',
    'IMEI',
    'IMEI 2',
    'Tombamento'
  ],
  ESTOQUE: [
    'Local',
    'Status',
    'Equipamento',
    'Modelo',
    'Imei/Serie',
    'Imei 2',
    'Tombamento',
    'Situação'
  ],
  MOVIMENTACOES: [
    'Modelo',
    'IMEI',
    'IMEI 2',
    'Tombo/Registro',
    'Motivo',
    'Funcionário',
    'Gerência',
    'Onde está o equipamento',
    'Data'
  ],
  LEMBRETES: [
    'ID',
    'ChatId',
    'UserId',
    'AgendadoParaISO',
    'Mensagem',
    'Status',
    'CriadoEmISO',
    'PayloadJSON'
  ]
};

/**
 * Executa a criacao completa do ambiente Sandbox no Google Drive:
 * - Cria a pasta "Sandbox_Bot_TI"
 * - Cria as 5 planilhas regionais, a BASE_REAL e o DASH
 * - Popula dados ficticios (funcionarios com aparelho, sem aparelho e itens no estoque)
 * - Salva os 7 IDs automaticamente nas ScriptProperties
 */
function criarAmbienteSandbox() {
  const timestamp = Utilities.formatDate(new Date(), 'America/Recife', 'yyyy-MM-dd_HHmm');
  const nomePasta = 'Sandbox_Bot_TI_' + timestamp;
  const pasta = DriveApp.createFolder(nomePasta);

  const dadosRegionais = _gerarDadosFicticiosRegionais();
  const idsSalvos = {};
  const links = {};
  const linhasDash = [];

  // 1. Criar as 5 planilhas regionais
  CONFIG.LOCALIDADES.forEach(function (localidade) {
    const ss = SpreadsheetApp.create('[SANDBOX] ' + localidade);
    const arquivo = DriveApp.getFileById(ss.getId());
    arquivo.moveTo(pasta);

    const aba = ss.getSheets()[0];
    aba.setName(CONFIG.ABAS.REGIONAL_PADRAO);

    const registros = dadosRegionais[localidade] || [];
    const matriz = [SANDBOX_HEADERS.REGIONAL].concat(registros);
    aba.getRange(1, 1, matriz.length, SANDBOX_HEADERS.REGIONAL.length).setValues(matriz);
    _estilizarCabecalho(aba, SANDBOX_HEADERS.REGIONAL.length);

    const propKey = CONFIG.LOCALIDADE_PROP_MAP[normalizarTexto(localidade)];
    idsSalvos[propKey] = ss.getId();
    links[localidade] = ss.getUrl();

    // Acumular linhas para o DASH consolidado
    registros.forEach(function (linha) {
      linhasDash.push([localidade].concat(linha));
    });
  });

  // 2. Criar planilha BASE_REAL (Estoque, Movimentacoes, Desligados e _Bot_Lembretes)
  const ssBaseReal = SpreadsheetApp.create('[SANDBOX] BASE_REAL');
  DriveApp.getFileById(ssBaseReal.getId()).moveTo(pasta);

  const abaEstoque = ssBaseReal.getSheets()[0];
  abaEstoque.setName(CONFIG.ABAS.ESTOQUE);
  const dadosEstoque = _gerarDadosFicticiosEstoque();
  const matrizEstoque = [SANDBOX_HEADERS.ESTOQUE].concat(dadosEstoque);
  abaEstoque.getRange(1, 1, matrizEstoque.length, SANDBOX_HEADERS.ESTOQUE.length).setValues(matrizEstoque);
  _estilizarCabecalho(abaEstoque, SANDBOX_HEADERS.ESTOQUE.length);

  const abaMov = ssBaseReal.insertSheet(CONFIG.ABAS.MOVIMENTACOES);
  abaMov.getRange(1, 1, 1, SANDBOX_HEADERS.MOVIMENTACOES.length).setValues([SANDBOX_HEADERS.MOVIMENTACOES]);
  _estilizarCabecalho(abaMov, SANDBOX_HEADERS.MOVIMENTACOES.length);

  const abaDesligados = ssBaseReal.insertSheet(CONFIG.ABAS.DESLIGADOS);
  abaDesligados.getRange(1, 1, 1, SANDBOX_HEADERS.DASH.length).setValues([SANDBOX_HEADERS.DASH]);
  _estilizarCabecalho(abaDesligados, SANDBOX_HEADERS.DASH.length);

  const abaLembretes = ssBaseReal.insertSheet(CONFIG.ABAS.LEMBRETES);
  abaLembretes.getRange(1, 1, 1, SANDBOX_HEADERS.LEMBRETES.length).setValues([SANDBOX_HEADERS.LEMBRETES]);
  _estilizarCabecalho(abaLembretes, SANDBOX_HEADERS.LEMBRETES.length);
  abaLembretes.hideSheet();

  idsSalvos.SHEET_ID_BASE_REAL = ssBaseReal.getId();
  links.BASE_REAL = ssBaseReal.getUrl();

  // 3. Criar planilha DASH (somente leitura pelo bot)
  const ssDash = SpreadsheetApp.create('[SANDBOX] DASH');
  DriveApp.getFileById(ssDash.getId()).moveTo(pasta);

  const abaDash = ssDash.getSheets()[0];
  abaDash.setName(CONFIG.ABAS.DASH_PRINCIPAL);
  const matrizDash = [SANDBOX_HEADERS.DASH].concat(linhasDash);
  abaDash.getRange(1, 1, matrizDash.length, SANDBOX_HEADERS.DASH.length).setValues(matrizDash);
  _estilizarCabecalho(abaDash, SANDBOX_HEADERS.DASH.length);

  idsSalvos.SHEET_ID_DASH = ssDash.getId();
  links.DASH = ssDash.getUrl();

  // 4. Salvar todos os IDs nas ScriptProperties
  PropertiesService.getScriptProperties().setProperties(idsSalvos, false);

  Logger.log('=== AMBIENTE SANDBOX CRIADO COM SUCESSO ===');
  Logger.log('Pasta no Drive: ' + pasta.getUrl());
  Object.keys(links).forEach(function (nome) {
    Logger.log('- ' + nome + ': ' + links[nome]);
  });
  Logger.log('Todos os 7 IDs foram salvos automaticamente nas ScriptProperties.');

  return { pastaUrl: pasta.getUrl(), ids: idsSalvos, links: links };
}

/**
 * Reconstroi o DASH do ambiente Sandbox lendo as 5 planilhas regionais.
 * Util durante testes para simular a atualizacao automatica do DASH real
 * sem depender de aprovacoes manuais de IMPORTRANGE.
 */
function sincronizarDashSandbox() {
  const ssDash = SpreadsheetApp.openById(getRequiredProperty('SHEET_ID_DASH'));
  const abaDash = ssDash.getSheetByName(CONFIG.ABAS.DASH_PRINCIPAL) || ssDash.getSheets()[0];
  const linhasConsolidadas = [];

  CONFIG.LOCALIDADES.forEach(function (localidade) {
    const ssReg = SpreadsheetApp.openById(getSheetIdPorLocalidade(localidade));
    const abaReg = ssReg.getSheets()[0];
    const dados = abaReg.getDataRange().getValues();
    for (var i = 1; i < dados.length; i++) {
      const linha = dados[i];
      const temConteudo = linha.some(function (cel) {
        return String(cel).trim() !== '';
      });
      if (temConteudo) {
        linhasConsolidadas.push([localidade].concat(linha));
      }
    }
  });

  abaDash.clearContents();
  const matriz = [SANDBOX_HEADERS.DASH].concat(linhasConsolidadas);
  abaDash.getRange(1, 1, matriz.length, SANDBOX_HEADERS.DASH.length).setValues(matriz);
  _estilizarCabecalho(abaDash, SANDBOX_HEADERS.DASH.length);
  Logger.log('DASH Sandbox sincronizado com ' + linhasConsolidadas.length + ' registros.');
}

function _estilizarCabecalho(aba, numColunas) {
  const headerRange = aba.getRange(1, 1, 1, numColunas);
  headerRange.setFontWeight('bold');
  headerRange.setBackground('#1f2937');
  headerRange.setFontColor('#ffffff');
  aba.setFrozenRows(1);
}

function _gerarDadosFicticiosRegionais() {
  return {
    Pernambuco: [
      ['CT-PE-01', 'Tecnico de Campo', 'Recife', 'Gerencia Recife Norte', 'Joao Silva', '000.000.000-01', '(81) 99999-0001', 'Celular', 'Motorola Moto G56', '351111111111001', '351111111111002', 'CMG56 - 0001'],
      ['CT-PE-01', 'Supervisor', 'Olinda', 'Gerencia Recife Norte', 'Maria Oliveira', '000.000.000-02', '(81) 99999-0002', 'Celular', 'Motorola Moto G56', '351111111111003', '351111111111004', 'CMG56 - 0002'],
      ['CT-PE-02', 'Auxiliar Operacional', 'Caruaru', 'Gerencia Agreste', 'Pedro Santos', '000.000.000-03', '(81) 99999-0003', '', '', '', '', '']
    ],
    Alagoas: [
      ['CT-AL-01', 'Tecnico de Campo', 'Maceio', 'Gerencia Maceio', 'Ana Costa', '000.000.000-04', '(82) 99999-0004', 'Celular', 'Samsung Galaxy A15', '352222222222001', '352222222222002', 'CSA15 - 0010'],
      ['CT-AL-01', 'Tecnico de Campo', 'Arapiraca', 'Gerencia Interior AL', 'Carlos Lima', '000.000.000-05', '(82) 99999-0005', '', '', '', '', '']
    ],
    'Piauí': [
      ['CT-PI-01', 'Tecnico de Campo', 'Teresina', 'Gerencia Teresina', 'Lucas Ferreira', '000.000.000-06', '(86) 99999-0006', 'Celular', 'Motorola Moto G56', '353333333333001', '353333333333002', 'CMG56 - 0020']
    ],
    Sergipe: [
      ['CT-SE-01', 'Supervisor', 'Aracaju', 'Gerencia Sergipe', 'Fernanda Souza', '000.000.000-07', '(79) 99999-0007', 'Celular', 'Motorola Moto G56', '354444444444001', '354444444444002', 'CMG56 - 0030'],
      ['CT-SE-01', 'Tecnico de Campo', 'Lagarto', 'Gerencia Sergipe', 'Rafael Alves', '000.000.000-08', '(79) 99999-0008', '', '', '', '', '']
    ],
    Administrativo: [
      ['CT-ADM-01', 'Analista Administrativo', 'Recife', 'Gerencia Administrativa', 'Juliana Mendes', '000.000.000-09', '(81) 99999-0009', 'Notebook', 'Dell Latitude 3440', 'SN-DELL-0001', '', 'CNTB - 0001']
    ]
  };
}

function _gerarDadosFicticiosEstoque() {
  return [
    ['Guabiraba', 'Novo', 'Celular', 'Motorola Moto G56', '359999999999001', '359999999999002', 'CMG56 - 0090', 'Na caixa lacrado'],
    ['Sergipe', 'Utilizavel', 'Celular', 'Motorola Moto G56', '359999999999003', '359999999999004', 'CMG56 - 0091', 'Formatado e testado'],
    ['Guabiraba', 'Aguardando Manutenção', 'Celular', 'Samsung Galaxy A15', '359999999999005', '', 'CSA15 - 0095', 'Tela trincada']
  ];
}

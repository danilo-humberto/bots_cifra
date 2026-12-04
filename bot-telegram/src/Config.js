/**
 * Config.js
 * Centraliza constantes de negocio, listas fechadas e leitura segura
 * das ScriptProperties do Google Apps Script.
 */

const CONFIG = {
  // Listas fechadas definidas nas regras de negocio (AGENTS.md)
  LOCAIS_ESTOQUE: ['Guabiraba', 'Sergipe'],
  STATUS_ESTOQUE: [
    'Aguardando Manutenção',
    'Em Manutenção',
    'Emergencial',
    'Inutilizavel',
    'Novo',
    'Sucata',
    'Utilizavel'
  ],
  LOCALIDADES: [
    'Pernambuco',
    'Alagoas',
    'Piauí',
    'Sergipe',
    'Administrativo'
  ],

  // Mapa entre nome normalizado da localidade e chave na ScriptProperties
  LOCALIDADE_PROP_MAP: {
    pernambuco: 'SHEET_ID_PERNAMBUCO',
    alagoas: 'SHEET_ID_ALAGOAS',
    piaui: 'SHEET_ID_PIAUI',
    sergipe: 'SHEET_ID_SERGIPE',
    administrativo: 'SHEET_ID_ADMINISTRATIVO'
  },

  // Nomes das abas principais
  ABAS: {
    DASH_PRINCIPAL: 'DASH',
    ESTOQUE: 'Estoque',
    MOVIMENTACOES: 'Movimentações',
    DESLIGADOS: 'Desligados',
    LEMBRETES: '_Bot_Lembretes',
    REGIONAL_PADRAO: 'Base'
  },

  // Modelo padrao da Gemini API (pode ser sobrescrito via ScriptProperty GEMINI_MODEL)
  DEFAULT_GEMINI_MODEL: 'gemini-3.5-flash-lite',

  // Textos padronizados escritos nas planilhas regionais (AGENTS.md)
  TEXTOS_ESPECIAIS: {
    APARELHO_NA_GERENCIA: 'aparelho na gerência',
    APARELHO_QUEBRADO_NA_GERENCIA: 'aparelho quebrado na gerência',
    VERIFICAR_DEPOIS: '(verificar depois)'
  },

  // Fuso horario padrao para formatacao de datas e lembretes
  TIMEZONE: 'America/Recife',

  // Tempo de retencao do cache de idempotencia do Telegram (em segundos)
  UPDATE_CACHE_TTL_SECONDS: 600,

  // Tempo de retencao da sessao conversacional no CacheService (em segundos)
  SESSION_TTL_SECONDS: 1800
};

/**
 * Normaliza texto para comparacao segura (remove acentos, espacos extras e deixa minusculo).
 * @param {*} valor
 * @returns {string}
 */
function normalizarTexto(valor) {
  if (valor === null || valor === undefined) return '';
  return String(valor)
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '')
    .trim()
    .toLowerCase();
}

/**
 * Normaliza identificadores de aparelho (tombamento ou IMEI) removendo espacos e pontuacao.
 * Ex: "CMG56 - 0001" -> "cmg560001"
 * @param {*} valor
 * @returns {string}
 */
function normalizarIdentificador(valor) {
  if (valor === null || valor === undefined) return '';
  return String(valor)
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '')
    .replace(/[^a-zA-Z0-9]/g, '')
    .toLowerCase();
}

/**
 * Compara o tombamento oficial da planilha (ex: "CMG56 - 0001") com o termo buscado
 * (ex: "CMG5600001", "CMG56 001", "CMG56 1"), tolerando diferencas de zeros a esquerda
 * comuns em transcricao de audio sem gerar falsos positivos.
 * @param {string} tombamentoPlanilha
 * @param {string} alvoNorm Ja normalizado via normalizarIdentificador
 * @returns {boolean}
 */
function correspondeTombamento(tombamentoPlanilha, alvoNorm) {
  if (!tombamentoPlanilha || !alvoNorm) return false;

  const tomboNorm = normalizarIdentificador(tombamentoPlanilha);
  if (tomboNorm === alvoNorm) return true;

  // Extrai prefixo e numero da formatacao oficial da planilha (ex: "CMG56 - 0001" -> "cmg56" e "1")
  const limpo = String(tombamentoPlanilha)
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '')
    .trim()
    .toLowerCase();

  const match = limpo.match(/^([a-z0-9]+)\s*[-/\s]+\s*0*([0-9]+)$/);
  if (!match) return false;

  const prefixo = match[1];
  const numeroSemZeros = match[2];
  const regexTolerante = new RegExp('^' + prefixo + '0*' + numeroSemZeros + '$');
  return regexTolerante.test(alvoNorm);
}

/**
 * Le uma propriedade obrigatoria das ScriptProperties.
 * @param {string} chave
 * @returns {string}
 */
function getRequiredProperty(chave) {
  const valor = PropertiesService.getScriptProperties().getProperty(chave);
  if (!valor || !valor.trim()) {
    throw new Error('Propriedade obrigatoria nao configurada nas ScriptProperties: ' + chave);
  }
  return valor.trim();
}

/**
 * Le uma propriedade opcional das ScriptProperties com valor padrao.
 * @param {string} chave
 * @param {string} padrao
 * @returns {string}
 */
function getOptionalProperty(chave, padrao) {
  const valor = PropertiesService.getScriptProperties().getProperty(chave);
  return valor && valor.trim() ? valor.trim() : padrao;
}

/**
 * Retorna a lista de IDs numericos (como strings) dos tecnicos autorizados na whitelist.
 * @returns {string[]}
 */
function getAllowedUserIds() {
  const raw = getOptionalProperty('ALLOWED_USER_IDS', '');
  if (!raw) return [];
  return raw
    .split(',')
    .map(function (id) {
      return id.trim();
    })
    .filter(function (id) {
      return id.length > 0;
    });
}

/**
 * Verifica se o user.id numerico do Telegram esta autorizado a usar o bot.
 * @param {number|string} userId
 * @returns {boolean}
 */
function isUsuarioAutorizado(userId) {
  if (userId === null || userId === undefined) return false;
  const permitidos = getAllowedUserIds();
  return permitidos.indexOf(String(userId)) !== -1;
}

/**
 * Retorna o ID da planilha regional a partir do nome da localidade.
 * @param {string} localidade
 * @returns {string}
 */
function getSheetIdPorLocalidade(localidade) {
  const chaveNorm = normalizarTexto(localidade);
  const propKey = CONFIG.LOCALIDADE_PROP_MAP[chaveNorm];
  if (!propKey) {
    throw new Error('Localidade desconhecida para mapeamento de planilha: ' + localidade);
  }
  return getRequiredProperty(propKey);
}

/**
 * Funcao auxiliar de diagnostico: lista quais configuracoes ja estao preenchidas
 * sem expor o valor completo de segredos.
 */
function verificarConfiguracao() {
  const props = PropertiesService.getScriptProperties().getProperties();
  const obrigatorias = [
    'TELEGRAM_BOT_TOKEN',
    'GEMINI_API_KEY',
    'ALLOWED_USER_IDS',
    'SHEET_ID_DASH',
    'SHEET_ID_BASE_REAL',
    'SHEET_ID_PERNAMBUCO',
    'SHEET_ID_ALAGOAS',
    'SHEET_ID_PIAUI',
    'SHEET_ID_SERGIPE',
    'SHEET_ID_ADMINISTRATIVO'
  ];

  const relatorio = obrigatorias.map(function (chave) {
    const existe = Boolean(props[chave] && props[chave].trim());
    return (existe ? '[OK] ' : '[PENDENTE] ') + chave;
  });

  Logger.log('=== DIAGNOSTICO DE CONFIGURACAO ===\n' + relatorio.join('\n'));
  return relatorio;
}

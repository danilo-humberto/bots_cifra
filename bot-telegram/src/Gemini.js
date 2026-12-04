/**
 * Gemini.js
 * Camada perceptual (OCR de foto de etiqueta e transcricao de audio) usando Gemini Flash.
 *
 * REGRA DE PRIVACIDADE (LGPD):
 * Nunca enviar CPF, telefone ou dados completos de funcionarios para a API do Gemini.
 * Enviar apenas a midia da etiqueta/audio para extracao do identificador ou texto curto.
 */

/**
 * Executa uma chamada multimodal para a Gemini API esperando JSON estruturado.
 * @param {string} prompt
 * @param {GoogleAppsScript.Base.Blob} blob
 * @param {string} mimeTypeFallback
 * @param {Object} responseSchema
 * @returns {Object}
 */
function _chamarGeminiMultimodal(prompt, blob, mimeTypeFallback, responseSchema) {
  const apiKey = getRequiredProperty('GEMINI_API_KEY');
  const modelo = getOptionalProperty('GEMINI_MODEL', CONFIG.DEFAULT_GEMINI_MODEL);
  const url = 'https://generativelanguage.googleapis.com/v1beta/models/' + encodeURIComponent(modelo) + ':generateContent';

  const blobMime = (blob.getContentType() || '').toLowerCase();
  const mimeValido = blobMime.indexOf('image/') === 0 || blobMime.indexOf('audio/') === 0;
  const mimeType = mimeValido ? blobMime : mimeTypeFallback;
  const base64Data = Utilities.base64Encode(blob.getBytes());

  const payload = {
    contents: [
      {
        parts: [
          { text: prompt },
          {
            inlineData: {
              mimeType: mimeType,
              data: base64Data
            }
          }
        ]
      }
    ],
    generationConfig: {
      temperature: 0.1,
      responseMimeType: 'application/json',
      responseSchema: responseSchema
    }
  };

  const resp = UrlFetchApp.fetch(url, {
    method: 'post',
    contentType: 'application/json',
    headers: {
      'x-goog-api-key': apiKey
    },
    payload: JSON.stringify(payload),
    muteHttpExceptions: true
  });

  const status = resp.getResponseCode();
  const corpo = resp.getContentText();

  if (status < 200 || status >= 300) {
    Logger.log('Erro Gemini API HTTP ' + status + ' (mimeType=' + mimeType + '): ' + corpo);
    var detalhe = '';
    try {
      const errJson = JSON.parse(corpo);
      if (errJson && errJson.error && errJson.error.message) {
        detalhe = ' - ' + errJson.error.message;
      }
    } catch (e) {
      // ignora erro de parse do corpo de erro
    }
    throw new Error('Falha na API do Gemini: HTTP ' + status + detalhe);
  }

  const parsed = JSON.parse(corpo);
  const textoJson =
    parsed &&
    parsed.candidates &&
    parsed.candidates[0] &&
    parsed.candidates[0].content &&
    parsed.candidates[0].content.parts &&
    parsed.candidates[0].content.parts[0] &&
    parsed.candidates[0].content.parts[0].text;

  if (!textoJson) {
    throw new Error('Gemini retornou resposta vazia ou sem texto estruturado.');
  }

  return JSON.parse(textoJson);
}

/**
 * Extrai o codigo de Tombamento (ex: "CMG56 - 0001") ou IMEI/Serie de uma foto de etiqueta.
 * @param {GoogleAppsScript.Base.Blob} fotoBlob
 * @returns {{identificador: string, tipo: string, confianca: string}}
 */
function extrairIdentificadorDeFoto(fotoBlob) {
  const prompt =
    'Voce e um leitor OCR de etiquetas patrimoniais de TI. ' +
    'Analise a imagem e extraia o codigo de TOMBAMENTO (geralmente letras e numeros como "CMG56 - 0001" ou similar) ' +
    'ou, se nao houver tombamento visivel, extraia o numero de IMEI (15 digitos) ou numero de serie. ' +
    'Retorne apenas o identificador limpo. Se nao for possivel ler com seguranca, retorne string vazia em identificador.';

  const schema = {
    type: 'OBJECT',
    properties: {
      identificador: { type: 'STRING' },
      tipo: {
        type: 'STRING',
        enum: ['TOMBAMENTO', 'IMEI', 'SERIE', 'NAO_IDENTIFICADO']
      },
      confianca: {
        type: 'STRING',
        enum: ['ALTA', 'MEDIA', 'BAIXA']
      }
    },
    required: ['identificador', 'tipo', 'confianca']
  };

  return _chamarGeminiMultimodal(prompt, fotoBlob, 'image/jpeg', schema);
}

/**
 * Transcreve um audio curto enviado pelo tecnico e tenta extrair um identificador
 * (Tombamento ou IMEI) caso o tecnico tenha ditado um codigo.
 * @param {GoogleAppsScript.Base.Blob} audioBlob
 * @param {string=} mimeType
 * @returns {{transcricao: string, identificador: string, tipo: string}}
 */
function extrairTextoDeAudio(audioBlob, mimeType) {
  const prompt =
    'Transcreva fielmente este audio em portugues do Brasil enviado por um tecnico de TI. ' +
    'Se o tecnico ditar um codigo de tombamento, ele segue o padrao "PREFIXO - NNNN" com hifen e 4 digitos no final ' +
    '(exemplos: "CMG56 - 0001", "CSA15 - 0010", "CNTB - 0001"). Formate o tombamento nesse padrao com hifen e exatamente 4 digitos no final, ' +
    'nao adicione zeros extras. ' +
    'Se for um IMEI (15 digitos) ou numero de serie, extraia apenas os caracteres limpos sem espacos. ' +
    'Se o audio nao contiver codigo de aparelho, deixe identificador vazio e preencha apenas transcricao.';

  const schema = {
    type: 'OBJECT',
    properties: {
      transcricao: { type: 'STRING' },
      identificador: { type: 'STRING' },
      tipo: {
        type: 'STRING',
        enum: ['TOMBAMENTO', 'IMEI', 'SERIE', 'TEXTO_LIVRE']
      }
    },
    required: ['transcricao', 'identificador', 'tipo']
  };

  return _chamarGeminiMultimodal(prompt, audioBlob, mimeType || 'audio/ogg', schema);
}

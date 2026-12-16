// Fitxers que poden ser un document d'identitat: el servidor només revisa (i emmascara) els que
// tenen «dni», «nif» o «nie» al nom, i els que es pugen amb un tipus d'aquests a contractes
// i sol·licituds. Han de coincidir amb `mentions_identity_document` del backend.
// «dni» val dins d'una paraula («fotodni»); la resta només com a paraula pròpia.
const IDENTITY_TEXT_RE = /dni|(?<![a-z])(?:nif|nie)(?![a-z])/i;

// Formats que el servei d'emmascarament sap llegir.
export const IDENTITY_FILE_EXTENSIONS = ['pdf', 'jpg', 'jpeg', 'png', 'webp', 'bmp'];

export const mentionsIdentityDocument = (text) =>
  !!text && IDENTITY_TEXT_RE.test(String(text).normalize('NFKD'));

export const hasReviewableExtension = (file) =>
  IDENTITY_FILE_EXTENSIONS.includes((file?.name?.split('.').pop() || '').toLowerCase());

// Si el fitxer es pot previsualitzar emmascarat: nom d'identitat i format que el servei llegeix.
export const isIdentityFileToPreview = (file) =>
  !!file && mentionsIdentityDocument(file.name) && hasReviewableExtension(file);

// Tipus del fitxer d'una previsualització: preval el que ha comprovat el servidor pel contingut
// (no el nom). Només es mostra com a PDF o imatge; qualsevol altre tipus es deixa buit.
export const previewMimeType = (serverType, blobType) => {
  const isShowable = (type) => type === 'application/pdf' || (type || '').startsWith('image/');
  return [serverType, blobType].find(isShowable) || '';
};

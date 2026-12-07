// Enllaç a la Seu Electrònica del Cadastre a partir d'una referència cadastral.
// La part de la finca són els 14 primers caràcters (7 + 7); si la referència
// és incompleta s'enllaça igualment amb el que hi ha. Retorna null si és buida
// o té menys de 7 caràcters.
export const getCadastralUrl = (code?: string | null): string | null => {
  const clean = (code ?? '').replace(/\s+/g, '').toUpperCase();
  if (clean.length < 7) return null;
  const rc1 = clean.slice(0, 7);
  const rc2 = clean.slice(7, 14);
  return `https://www1.sedecatastro.gob.es/CYCBienInmueble/OVCListaBienes.aspx?rc1=${rc1}&rc2=${rc2}`;
};

// Una referència cadastral vàlida té 14 caràcters (finca) o 20 (immoble):
// els 14 de la finca més 4 dígits i 2 lletres de control. Només alfanumèrics.
export const isValidCadastral = (code?: string | null): boolean => {
  const clean = (code ?? '').replace(/\s+/g, '').toUpperCase();
  return /^[0-9A-Z]{14}([0-9]{4}[A-Z]{2})?$/.test(clean);
};

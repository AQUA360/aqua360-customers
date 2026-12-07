// Extensió segons el tipus del fitxer, per als documents que no tenen nom desat.
const EXTENSION_BY_MIME: Record<string, string> = {
  'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet': 'xlsx',
  'application/vnd.ms-excel': 'xls',
  'application/pdf': 'pdf',
  'application/zip': 'zip',
  'application/x-zip-compressed': 'zip',
  'text/csv': 'csv',
  'text/plain': 'txt',
};

/**
 * Nom amb què es desa un informe descarregat: el nom real del document (que ja porta la
 * seva extensió: .xlsx, .txt, .dat, .zip…) i, si no en té, `report_<id>` amb l'extensió
 * que correspon al tipus del fitxer. Mai una extensió fixa: un informe de text desat com
 * a .xlsx no s'obre.
 */
export function reportDownloadFilename(
  documentName: string | null | undefined,
  documentId: number | string,
  file?: Blob | null,
): string {
  if (documentName) return documentName;
  const mime = (file?.type || '').split(';')[0].trim().toLowerCase();
  const extension = EXTENSION_BY_MIME[mime];
  return extension ? `report_${documentId}.${extension}` : `report_${documentId}`;
}

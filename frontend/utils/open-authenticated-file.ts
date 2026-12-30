import { useToast } from 'vue-toastification';

class FileNotFoundError extends Error {
  constructor() {
    super('FILE_NOT_FOUND');
    this.name = 'FileNotFoundError';
  }
}

function openBlobInNewTab(blob: Blob, reservedWindow?: Window | null): void {
  // Les imatges (p. ex. un plànol en JPG) es mostren amb el seu tipus; la resta, com a PDF.
  // Un SVG no: pot portar scripts, i la URL blob: té l'origen del frontend (i el token).
  const mimeType = blob.type.split(';')[0].trim().toLowerCase();
  const isRasterImage = mimeType.startsWith('image/') && mimeType !== 'image/svg+xml';
  const typedBlob = blob.type === 'application/pdf' || isRasterImage
    ? blob
    : new Blob([blob], { type: 'application/pdf' });
  const objectUrl = URL.createObjectURL(typedBlob);
  // Si ja hi ha una pestanya reservada (oberta abans del treball asíncron), s'hi carrega el fitxer
  let newWindow: Window | null = reservedWindow || null;
  if (newWindow) {
    newWindow.location.href = objectUrl;
  } else {
    newWindow = window.open(objectUrl, '_blank');
  }

  if (!newWindow) {
    URL.revokeObjectURL(objectUrl);
    return;
  }

  const revokeWhenClosed = window.setInterval(() => {
    if (newWindow.closed) {
      URL.revokeObjectURL(objectUrl);
      window.clearInterval(revokeWhenClosed);
    }
  }, 500);
}

function downloadBlob(blob: Blob, filename: string): void {
  const objectUrl = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = objectUrl;
  link.download = filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(objectUrl), 250);
}

function filenameFromResponse(res: Response, url: string): string {
  const disposition = res.headers.get('Content-Disposition');
  if (disposition) {
    const utf8Match = disposition.match(/filename\*=UTF-8''([^;]+)/i);
    if (utf8Match) return decodeURIComponent(utf8Match[1]);
    const match = disposition.match(/filename="?([^";]+)"?/i);
    if (match?.[1]) return match[1];
  }
  try {
    const name = new URL(url, window.location.href).pathname.split('/').pop();
    if (name) return name;
  } catch {
    /* ignore */
  }
  return 'download';
}

// Obre un document del gestor documental. El servidor no sempre n'indica el tipus (en disc envia
// `application/octet-stream`), així que es dedueix del nom: PDF i imatges es mostren; la resta es descarrega.
export function openDocumentBlob(file: Blob, filename: string): void {
  const types: Record<string, string> = {
    pdf: 'application/pdf',
    png: 'image/png',
    jpg: 'image/jpeg',
    jpeg: 'image/jpeg',
    gif: 'image/gif',
    webp: 'image/webp',
  };
  const type = types[filename.split('.').pop()?.toLowerCase() || ''];
  if (type) {
    openBlobInNewTab(new Blob([file], { type }));
  } else {
    downloadBlob(file, filename || 'document');
  }
}

// El PDF definitiu d'una factura només es desa al gestor documental (`invoice_file`);
// `invoice_file_template` només guarda la previsualització provisional.
export function invoiceHasPdf(invoice: any): boolean {
  return !!(invoice?.invoice_file || invoice?.invoice_file_template);
}

export async function openInvoicePdf(invoice: any): Promise<void> {
  if (!invoice?.invoice_file) {
    if (invoice?.invoice_file_template) await openAuthenticatedFileUrl(invoice.invoice_file_template);
    return;
  }

  const toast = useToast();
  const { $i18n, $DocumentManagerApiService } = useNuxtApp();
  try {
    const file = await $DocumentManagerApiService.viewDocument(invoice.invoice_file);
    openBlobInNewTab(file);
  } catch (error) {
    console.error(error);
    toast.error($i18n.t('common.error'));
    throw error;
  }
}

// Nom de fitxer d'una factura: la sèrie i el número (`serie_final`), sense barres.
export function invoicePdfFileName(invoice: any): string {
  return `${String(invoice?.serie_final || invoice?.token || 'factura').replace(/\//g, '_')}.pdf`;
}

// Descarrega directament el PDF de la factura amb el nom de la sèrie i el número.
export async function downloadInvoicePdf(invoice: any): Promise<void> {
  const fileName = invoicePdfFileName(invoice);
  if (!invoice?.invoice_file) {
    if (invoice?.invoice_file_template) {
      await openAuthenticatedFileUrl(invoice.invoice_file_template, false, fileName);
    }
    return;
  }

  const toast = useToast();
  const { $i18n, $DocumentManagerApiService } = useNuxtApp();
  try {
    const file = await $DocumentManagerApiService.viewDocument(invoice.invoice_file);
    downloadBlob(file, fileName);
  } catch (error) {
    console.error(error);
    toast.error($i18n.t('common.error'));
    throw error;
  }
}

export async function openAuthenticatedFileUrl(
  url: string, is_pdf = true, downloadName?: string, reservedWindow?: Window | null,
  extraHeaders?: Record<string, string>,
): Promise<void> {
  const toast = useToast();
  const { $i18n } = useNuxtApp();

  try {
    const authToken = localStorage.getItem('auth_token') || '';
    const config = useRuntimeConfig();
    const isAlreadyResolvable = /^[a-z][a-z0-9+.-]*:/i.test(url);
    const resolvedUrl = isAlreadyResolvable ? url : `${config.public.apiHost}${url}`;
    const res = await fetch(resolvedUrl, {
      headers: { Authorization: `Token ${authToken}`, ...(extraHeaders || {}) },
    });

    if (!res.ok) {
      if (res.status === 404) {
        throw new FileNotFoundError();
      }
      const errText = await res.text().catch(() => '');
      throw new Error(errText || $i18n.t('common.error'));
    }

    const blob = await res.blob();
    if (is_pdf) {
      openBlobInNewTab(blob, reservedWindow);
    } else {
      downloadBlob(blob, downloadName || filenameFromResponse(res, resolvedUrl));
    }
  } catch (error) {
    reservedWindow?.close();
    console.error(error);
    if (error instanceof FileNotFoundError) {
      toast.error($i18n.t('common.file_not_found'));
    } else {
      toast.error($i18n.t('common.error'));
    }
    throw error;
  }
}

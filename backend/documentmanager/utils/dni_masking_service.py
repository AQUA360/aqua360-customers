"""
Emmascarament de DNI en imatges i PDFs que es pugen al programa.

Quan la funció està activada (per defecte; ConfigProject `DNI_MASKING_ENABLED`, que es desactiva
amb `false`), es revisen només els fitxers que poden ser un document d'identitat: els que es pugen
amb un tipus de DNI/NIF/NIE a contractes i sol·licituds, i els que tenen «dni», «nif» o
«nie» al nom (`mentions_identity_document`). La resta es desa tal com arriba (l'OCR és car). Els
documents que genera el programa (factures, cartes, documents de pagament, exportacions...) no
es revisen mai. Un fitxer només es revisa una vegada (`_dni_checked`) i hi arriba per tres camins:
- `documentmanager.upload_handlers`: gestor de pujades de Django (`FILE_UPLOAD_HANDLERS`) que
  revisa els fitxers multipart amb un nom d'identitat; cobreix qualsevol vista (contractes,
  sol·licituds, connexions, oficina virtual...) i també els camps `FileField` que es desen directament.
- `mask_uploaded_file`: el que fan servir les vistes que saben el tipus del document (contractes i
  sol·licituds) i la previsualització, que revisen el fitxer sigui quin sigui el nom.
- `upload_document(mask_dni=True)`: opcional, per a un fitxer d'un usuari que no arriba com a pujada
  multipart (p. ex. un document en base64 dins d'un JSON). Per defecte no revisa res.

- Imatges (JPEG, PNG, WebP, BMP, TIFF d'un sol fotograma) i PDFs d'una o dues pàgines amb una
  imatge gran (escanejats o fotografiats). La resta de fitxers no es toquen ni es llegeixen.
- Es fa OCR amb Tesseract i es decideix si la imatge o la pàgina és un DNI espanyol:
  · Revers: línia MRZ (`IDESP...` o línies amb molts `<`) o diverses etiquetes del revers.
    S'emmascara tot el revers (la zona de la targeta).
  · Davant: etiquetes del davant i número de suport. S'emmascara el número de suport.
- Si no és un DNI, el fitxer es desa exactament com ha arribat. Si l'OCR falla o no hi és,
  també (es deixa a l'avís del registre): una pujada mai no falla per aquest motiu.
- En una imatge s'escriu una còpia nova sense metadades EXIF; en un PDF es fan redaccions reals
  (el text i els píxels de sota s'esborren, no es tapen només amb un rectangle).

Mai s'escriu al registre el text reconegut: només recomptes.
"""
import contextvars
import difflib
import io
import logging
import math
import re
import time
import traceback
import unicodedata
from dataclasses import dataclass

logger = logging.getLogger(__name__)


def _log(message, *args):
    """Traça de diagnòstic (print, sempre visible a la consola). Mai text llegit ni noms de fitxer."""
    print('[DNI] ' + (message % args if args else message), flush=True)

DNI_MASKING_ENABLED_TOKEN = 'DNI_MASKING_ENABLED'

MAX_PDF_PAGES = 3
MAX_FILE_BYTES = 25 * 1024 * 1024
MAX_IMAGE_PIXELS = 50_000_000
# Per sota d'aquesta mida (costat llarg, en píxels) el text d'un DNI no es pot llegir: no es mira.
MIN_IMAGE_SIDE = 400
# L'OCR es fa a aquesta mida màxima (costat llarg); les caixes es tornen a l'escala original.
OCR_MAX_SIDE = 2200
# Les imatges més petites que això s'amplien fins a OCR_MAX_SIDE (com a màxim x3) abans de l'OCR:
# l'etiqueta i el número de suport són text molt petit i es llegeixen malament a mida original.
OCR_UPSCALE_BELOW = 1800
OCR_MAX_UPSCALE = 3
OCR_TIMEOUT_SECONDS = 30
# Paraules a partir de les quals una imatge dreta sense DNI es pot considerar un full de text.
UPRIGHT_MIN_WORDS = 40
# Un text cap per avall també és horitzontal i dona moltes paraules, però gairebé cap de llegida amb
# confiança: es considera ben orientat només si es llegeix bé (la detecció d'orientació de Tesseract
# no serveix amb targetes: diu l'inrevés).
UPRIGHT_MIN_READ_RATIO = 0.15
# Puntuació a partir de la qual una orientació és clara i no se'n proven altres.
ORIENTATION_CONFIDENT_SCORE = 9
ORIENTATION_MIN_HORIZONTAL = 0.6
# Termini únic per a tota la lectura d'un fitxer (totes les orientacions, targetes i imatges d'un PDF).
OCR_TOTAL_BUDGET_SECONDS = 90
# Desinclinat: mida de l'anàlisi i inclinació mínima (en graus) per corregir-la.
SKEW_ANALYSIS_SIDE = 700
SKEW_MIN_DEGREES = 2.0
OCR_LANGS = 'spa+eng'
PDF_RENDER_DPI = 200
# Màxim de píxels d'una renderització de PDF (la memòria que es reserva); per sobre, es baixa la resolució
# i, si no s'arriba a una resolució útil, no es renderitza i la revisió queda incompleta.
MAX_RENDER_PIXELS = 30_000_000
MIN_USEFUL_RENDER_DPI = 72
PDF_MIN_RENDER_DPI = 100
# Dins d'un PDF es mira cada imatge per separat, però només les que ocupen almenys aquesta part
# de la pàgina (logotips i similars queden fora; els PDFs generats pel programa són text i no
# passen mai per l'OCR) i com a màxim aquest nombre per pàgina.
PDF_MIN_IMAGE_COVERAGE = 0.05
PDF_MAX_IMAGES_PER_PAGE = 4

ALLOWED_IMAGE_FORMATS = {'JPEG', 'PNG', 'WEBP', 'BMP', 'TIFF'}

# Una targeta té poc text; una pàgina amb més paraules no és un DNI.
MAX_WORDS_ON_CARD = 150
# Marge que s'afegeix al voltant del text del revers perquè la caixa cobreixi tota la targeta.
BACK_MARGIN = 0.12
# Si la caixa del revers queda a menys d'aquesta fracció de la vora de la imatge, s'hi allarga: l'OCR
# no llegeix mai tota la targeta (vores, línies MRZ) i el revers s'ha de tapar sencer.
BACK_SNAP_TO_EDGE = 0.20

FRONT_KEYWORDS = {
    'DOCUMENTO', 'NACIONAL', 'IDENTIDAD', 'APELLIDOS', 'NOMBRE', 'SEXO', 'NACIONALIDAD',
    'VALIDEZ', 'SOPORTE', 'SUPPORT', 'SURNAME', 'NATIONALITY', 'ESPANA', 'ESP',
    # Targeta de residència (NIE)
    'RESIDENCE', 'PERMIT', 'TITRE', 'SEJOUR', 'RESIDENCIA', 'PERMISO', 'EXTRANJERO',
}
BACK_KEYWORDS = {'DOMICILIO', 'NACIMIENTO', 'EQUIPO', 'HIJO', 'HIJA', 'HIJOA', 'PROVINCIA'}
# Sense línia MRZ, el revers només es reconeix per les etiquetes si hi ha alguna paraula que només té el
# revers del DNI («Equipo», «Hijo/a de»): «domicilio», «nacimiento» i «provincia» surten a qualsevol formulari.
BACK_SPECIFIC_KEYWORDS = {'EQUIPO', 'HIJO', 'HIJA', 'HIJOA'}
# Revers sense MRZ: el patró que només té el revers del DNI, «Hijo/a de» (seguit de noms) i «Equipo»
# junts. Un padró o una carta poden dir «hijo de» o «equipo», però no tots dos.
BACK_FILIATION_WORDS = {'HIJO', 'HIJA', 'HIJOA'}
# Un codi de 3 lletres i 6 xifres sense etiqueta «Soporte» al costat només es tapa si es llegeix el
# davant sencer (línia d'ancoratge o moltes etiquetes).
FRONT_STRONG_KEYWORDS = 6
SUPPORT_LABELS = ('SOPORT', 'SUPPORT')
# Número de suport: 3 lletres + 6 xifres (p. ex. «CAA000000»). L'OCR confon sovint 0 amb O/Q/D,
# 1 amb I/L, 5 amb S, 8 amb B, 2 amb Z i 6 amb G, així que s'accepten aquestes confusions.
_DIGIT_LIKE = set('0123456789OQDGILSBZ')
_LETTER_LIKE = set('ABCDEFGHIJKLMNOPQRSTUVWXYZ0158')
MRZ_FILLER_MIN = 6

# L'ovalat de dalt a la dreta del DNI 4.0 repeteix el número de suport, però l'OCR no el llegeix
# (text petit sobre un fons carregat): se situa per posició. L'ancoratge és la línia de baix
# («DOCUMENTO NACIONAL DE IDENTIDAD / NATIONAL IDENTITY CARD»), que sí es llegeix bé. La zona es
# dona en fraccions de la longitud d'aquesta línia (valen per a qualsevol mida de foto), sobre
# l'eix de la línia (u, cap a la dreta) i la seva perpendicular (v, negatiu cap amunt), amb marge.
BADGE_U = (0.66, 0.88)
BADGE_V = (-0.89, -0.72)
# Altres dades del davant que s'emmascaren per posició, amb el mateix marc que l'ovalat: origen a
# l'esquerra de la línia de baix («DOCUMENTO NACIONAL DE IDENTIDAD / NATIONAL IDENTITY CARD»), eix u
# al llarg de la línia, eix v perpendicular (negatiu cap amunt) i unitat = llargada de la línia.
# Cada zona és ((u_min, u_max), (v_min, v_max)).
FRONT_POSITIONAL_REGIONS = {
    'ovalat': (BADGE_U, BADGE_V),
    'emissió': ((-0.02, 0.335), (-0.385, -0.285)),
    # També per posició: l'OCR no sempre llegeix el número de suport (sobretot en escanejats inclinats).
    'número de suport': ((-0.02, 0.32), (-0.255, -0.17)),
    'número sota la foto petita': ((0.75, 1.02), (-0.29, -0.205)),
    'número al costat de la signatura': ((0.66, 1.04), (-0.12, -0.02)),
}

# DNI 3.0: no té la línia de baix; el marc s'ajusta a les etiquetes del davant, que es llegeixen bé.
# Coordenades d'una mostra de 500 px d'ample: etiqueta -> (esquerra, centre vertical).
FRONT_30_ANCHORS = {
    'APELLIDOS': (200.5, 94.0),
    'NOMBRE': (200.5, 135.0),
    'SEXO': (200.5, 162.0),
    'NACIONALIDAD': (266.0, 162.0),
    'FECHA': (200.5, 190.5),
    'NACIMIENTO': (237.5, 190.5),
    'VALIDEZ': (285.5, 217.0),
}
FRONT_30_MIN_ANCHORS = 3
FRONT_30_MAX_RESIDUAL = 12.0  # en píxels de la mostra: descarta etiquetes mal llegides
# Zones (left, top, right, bottom) en les coordenades de la mostra.
FRONT_30_REGIONS = {
    'número de suport': (198, 208, 278, 238),
    'ovalat': (365, 58, 421, 87),
    'número sota la foto petita': (386, 193, 442, 214),
    'número al costat de la signatura': (385, 254, 472, 280),
}
BADGE_LINE_MIN_WORDS = 5

# Targeta de residència (NIE): el davant s'ancora a la línia de baix «RESIDENCE PERMIT / TITRE DE
# SEJOUR» (origen a l'esquerra de «RESIDENCE», unitat = llargada de la línia, com al DNI 4.0).
# Es tapen els dos números de suport de dalt (a la dreta i a l'esquerra sota el logotip) i el
# número de baix a la dreta; el número de NIE queda visible, com el número del DNI.
NIE_LINE_WORDS = {'PERMIT', 'TITRE', 'SEJOUR', 'DE'}
NIE_LINE_MIN_WORDS = 3
NIE_POSITIONAL_REGIONS = {
    'número de suport (dalt a la dreta)': ((0.76, 1.50), (-1.52, -1.35)),
    'número de suport (sota el logotip)': ((-1.03, -0.55), (-1.33, -1.19)),
    'número de baix a la dreta': ((0.96, 1.49), (-0.22, -0.06)),
}

# Una zona buida entre paraules separa dues targetes si fa més que això per l'alçada mitjana del text.
SPLIT_MIN_GAP_FACTOR = 0.8

# Separació de targetes per la imatge (davant i revers junts, amb fons buit entremig): files o
# columnes quasi uniformes i molt clares (o molt fosques) són fons; el que queda entre fons són
# targetes. L'OCR no serveix per delimitar el revers: només en llegeix una part.
SEGMENT_ANALYSIS_SIDE = 600
SEGMENT_UNIFORM_FRACTION = 0.97
SEGMENT_UNIFORM_TOLERANCE = 10
SEGMENT_BRIGHT_MIN = 240
SEGMENT_DARK_MAX = 25
SEGMENT_MIN_GAP_FRACTION = 0.008
SEGMENT_MIN_SIZE_FRACTION = 0.10
SEGMENT_MARGIN = 0.01
# Una targeta acompanyant d'un davant confirmat és el seu revers si fa una mida semblant.
COMPANION_SIZE_RATIO = (0.75, 1.33)

FRONT_MIN_KEYWORDS = 3
BACK_MIN_KEYWORDS = 3


@dataclass
class Word:
    text: str
    left: int
    top: int
    width: int
    height: int
    conf: float = -1.0

    @property
    def right(self):
        return self.left + self.width

    @property
    def bottom(self):
        return self.top + self.height

    @property
    def center_x(self):
        return self.left + self.width / 2

    @property
    def center_y(self):
        return self.top + self.height / 2


def is_dni_masking_enabled():
    """
    Si l'emmascarament de DNI està activat, segons ConfigProject `DNI_MASKING_ENABLED`. Per defecte
    sí: sense aquest ConfigProject (abans de la migració) també està activat; només es desactiva
    amb el valor 'false' (o buit).
    """
    from coredata.models import ConfigProject

    config = ConfigProject.objects.filter(token=DNI_MASKING_ENABLED_TOKEN).first()
    if not config:
        return True
    if not config.value:
        return False
    return config.value.strip().lower() == 'true'


def _normalize(text):
    """Majúscules, sense accents ni signes (conserva lletres i xifres)."""
    text = unicodedata.normalize('NFKD', text or '')
    text = ''.join(ch for ch in text if not unicodedata.combining(ch)).upper()
    return re.sub(r'[^A-Z0-9]', '', text)


# --------------------------------------------------------------------------------------
# Detecció (només sobre la llista de paraules: sense imatges, es pot provar sense OCR)
# --------------------------------------------------------------------------------------

def _has_mrz(words):
    if any(w.text.upper().startswith('IDESP') or (w.text.upper().startswith('IR') and w.text.count('<') >= 3) for w in words):
        return True
    filler_lines = [w for w in words if w.text.count('<') >= MRZ_FILLER_MIN]
    return len(filler_lines) >= 2


def _is_support_number(normalized):
    """Si el text normalitzat sembla un número de suport (tolerant a les confusions de l'OCR)."""
    if len(normalized) != 9:
        return False
    letters, digits = normalized[:3], normalized[3:]
    if not all(ch in _LETTER_LIKE for ch in letters) or not all(ch in _DIGIT_LIKE for ch in digits):
        return False
    return sum(ch.isdigit() for ch in digits) >= 2


def _near_support_label(box, words):
    """Si hi ha una etiqueta «Soporte» a la mateixa línia (a l'esquerra) o just a sobre de la paraula."""
    for label in words:
        if label is box or not _normalize(label.text).startswith(SUPPORT_LABELS):
            continue
        same_line = abs(box.center_y - label.center_y) <= label.height and box.left >= label.right
        just_below = (
            0 < box.top - label.bottom <= label.height * 2.5
            and box.left < label.right + label.width
            and box.right > label.left - label.width
        )
        if same_line or just_below:
            return True
    return False


def _support_number_boxes(words):
    """Paraules que són (o semblen) el número de suport del davant."""
    boxes = []
    for word in words:
        if _is_support_number(_normalize(word.text)):
            boxes.append(word)

    for label in words:
        if not _normalize(label.text).startswith(SUPPORT_LABELS):
            continue
        for word in words:
            if word is label or word in boxes:
                continue
            normalized = _normalize(word.text)
            if len(normalized) < 6 or not any(ch.isdigit() for ch in normalized):
                continue
            same_line = abs(word.center_y - label.center_y) <= label.height and word.left >= label.right
            just_below = (
                0 < word.top - label.bottom <= label.height * 2.5
                and word.left < label.right + label.width
                and word.right > label.left - label.width
            )
            if same_line or just_below:
                boxes.append(word)
    return boxes


def _is_similar(text, target, threshold=0.8):
    """Si el text s'assembla a la paraula buscada (l'OCR llegeix «DOCUMIENTO» per «DOCUMENTO»)."""
    normalized = _normalize(text)
    return normalized == target or (
        len(normalized) >= len(target) - 2
        and difflib.SequenceMatcher(None, normalized, target).ratio() >= threshold
    )


def _front_frame(words):
    """
    Marc de coordenades del davant (origen_x, origen_y, llargada, cos, sin), ancorat a la línia de
    baix «DOCUMENTO NACIONAL DE IDENTIDAD / NATIONAL IDENTITY CARD», o None si no es troba.
    """
    for anchor in words:
        if not _is_similar(anchor.text, 'DOCUMENTO'):
            continue
        line = [
            w for w in words
            if abs(w.center_y - anchor.center_y) <= max(anchor.height, 10) * 0.6 and w.left >= anchor.left - 2
        ]
        normalized = {_normalize(w.text) for w in line}
        if len(line) < BADGE_LINE_MIN_WORDS or not ({'NATIONAL', 'CARD', 'CARO'} & normalized):
            continue
        last = max(line, key=lambda w: w.right)
        length = last.right - anchor.left
        if length <= 0:
            continue
        angle = math.atan2(last.center_y - anchor.center_y, last.center_x - anchor.center_x)
        return anchor.left, anchor.center_y, length, math.cos(angle), math.sin(angle)
    return None


def _nie_front_frame(words):
    """Marc del davant d'una targeta de residència, ancorat a «RESIDENCE PERMIT / TITRE DE SEJOUR»."""
    for anchor in words:
        if not _is_similar(anchor.text, 'RESIDENCE'):
            continue
        line = [
            w for w in words
            if w is not anchor and abs(w.center_y - anchor.center_y) <= max(anchor.height, 10) * 0.8
            and w.left > anchor.left
        ]
        if len({_normalize(w.text) for w in line} & NIE_LINE_WORDS) < NIE_LINE_MIN_WORDS:
            continue
        last = max(line, key=lambda w: w.right)
        length = last.right - anchor.left
        if length <= 0:
            continue
        angle = math.atan2(last.center_y - anchor.center_y, last.center_x - anchor.center_x)
        return anchor.left, anchor.center_y, length, math.cos(angle), math.sin(angle)
    return None


def _frame_region(frame, u_range, v_range):
    """Caixa (left, top, right, bottom) d'una zona del marc del davant."""
    origin_x, origin_y, length, cos, sin = frame
    xs, ys = [], []
    for u in u_range:
        for v in v_range:
            xs.append(origin_x + length * (u * cos - v * sin))
            ys.append(origin_y + length * (u * sin + v * cos))
    return (min(xs), min(ys), max(xs), max(ys))


def _front_30_transform(words):
    """
    Transformació de semblança (a, b) de les coordenades de la mostra a les de la imatge, com a
    nombres complexos (z_imatge = a * z_mostra + b), ajustada a les etiquetes del davant del
    DNI 3.0 que l'OCR ha llegit, o None si no n'hi ha prou o no quadren.
    """
    pairs = {}
    for word in words:
        label = _normalize(word.text)
        if label in FRONT_30_ANCHORS and label not in pairs:
            template = complex(*FRONT_30_ANCHORS[label])
            pairs[label] = (template, complex(word.left, word.center_y))
    while len(pairs) >= FRONT_30_MIN_ANCHORS:
        templates = [t for t, _ in pairs.values()]
        observed = [o for _, o in pairs.values()]
        mean_t, mean_o = sum(templates) / len(templates), sum(observed) / len(observed)
        spread = sum(abs(t - mean_t) ** 2 for t in templates)
        if spread <= 0:
            return None
        a = sum((t - mean_t).conjugate() * (o - mean_o) for t, o in zip(templates, observed)) / spread
        b = mean_o - a * mean_t
        if not 0.3 <= abs(a) <= 12:
            return None
        residuals = {k: abs(a * t + b - o) / abs(a) for k, (t, o) in pairs.items()}
        worst = max(residuals, key=residuals.get)
        if residuals[worst] <= FRONT_30_MAX_RESIDUAL:
            return a, b
        del pairs[worst]
    return None


def _front_30_regions(words):
    transform = _front_30_transform(words)
    if transform is None:
        return []
    a, b = transform
    regions = []
    for left, top, right, bottom in FRONT_30_REGIONS.values():
        corners = [a * complex(x, y) + b for x in (left, right) for y in (top, bottom)]
        regions.append((
            min(c.real for c in corners), min(c.imag for c in corners),
            max(c.real for c in corners), max(c.imag for c in corners),
        ))
    return regions


def _positional_front_regions(words):
    """Zones del davant que s'emmascaren per posició (ovalat, emissió, naixement i números)."""
    frame = _front_frame(words)
    if frame is not None:
        return [_frame_region(frame, u_range, v_range) for u_range, v_range in FRONT_POSITIONAL_REGIONS.values()]
    regions = _front_30_regions(words)
    if regions:
        return regions
    frame = _nie_front_frame(words)
    if frame is not None:
        return [_frame_region(frame, u_range, v_range) for u_range, v_range in NIE_POSITIONAL_REGIONS.values()]
    return []


def _bounding_box(words, margin):
    left = min(w.left for w in words)
    top = min(w.top for w in words)
    right = max(w.right for w in words)
    bottom = max(w.bottom for w in words)
    pad_x = (right - left) * margin
    pad_y = (bottom - top) * margin
    return (left - pad_x, top - pad_y, right + pad_x, bottom + pad_y)


def _has_back_pattern(words):
    """Si hi ha text propi del revers: «Hijo/a de ...» (en l'ordre de lectura) i «Equipo», que surten junts."""
    texts = [_normalize(w.text) for w in words]
    filiation = any(
        text in BACK_FILIATION_WORDS and i + 1 < len(texts) and texts[i + 1] == 'DE'
        for i, text in enumerate(texts)
    )
    return filiation and 'EQUIPO' in texts


def _classify(words):
    """(és_davant, és_revers, etiquetes_davant, etiquetes_revers, mrz) d'un grup de paraules."""
    normalized = {_normalize(w.text) for w in words}
    front_hits = len(FRONT_KEYWORDS & normalized)
    back_hits = len(BACK_KEYWORDS & normalized)
    mrz = _has_mrz(words)
    back_by_labels = back_hits >= BACK_MIN_KEYWORDS and bool(BACK_SPECIFIC_KEYWORDS & normalized) and _has_back_pattern(words)
    if back_hits >= BACK_MIN_KEYWORDS and not back_by_labels and not mrz and _run.get() is not None:
        _run.get().ambiguous_back = True  # pot ser un revers mal llegit: no es tapa, però s'avisa
    return front_hits >= FRONT_MIN_KEYWORDS, mrz or back_by_labels, front_hits, back_hits, mrz


def _front_regions(words):
    positional = _positional_front_regions(words)
    boxes = _support_number_boxes(words)
    if not positional and len(FRONT_KEYWORDS & {_normalize(w.text) for w in words}) < FRONT_STRONG_KEYWORDS:
        # Sense la línia d'ancoratge ni gaires etiquetes del davant, només es tapa el que té l'etiqueta «Soporte» al costat.
        boxes = [b for b in boxes if _near_support_label(b, words)]
    regions = [(b.left - 4, b.top - 4, b.right + 4, b.bottom + 4) for b in boxes]
    regions.extend(positional)
    return regions


def _back_region(words, image_size=None):
    """Caixa de la targeta del revers: la de les paraules amb marge, allargada fins a la vora
    de la imatge si hi és a prop."""
    left, top, right, bottom = _bounding_box(words, BACK_MARGIN)
    if image_size:
        width, height = image_size
        snap_x, snap_y = width * BACK_SNAP_TO_EDGE, height * BACK_SNAP_TO_EDGE
        left = 0 if left < snap_x else left
        top = 0 if top < snap_y else top
        right = width if width - right < snap_x else right
        bottom = height if height - bottom < snap_y else bottom
    return (left, top, right, bottom)


def _background_flags(array, axis):
    """Files (axis=1) o columnes (axis=0) que són fons: molt uniformes i molt clares o molt fosques."""
    import numpy as np

    median = np.median(array, axis=axis)
    shape = (-1, 1) if axis == 1 else (1, -1)
    uniform = (np.abs(array - median.reshape(shape)) <= SEGMENT_UNIFORM_TOLERANCE).mean(axis=axis)
    return (uniform >= SEGMENT_UNIFORM_FRACTION) & ((median >= SEGMENT_BRIGHT_MIN) | (median <= SEGMENT_DARK_MAX))


def _content_runs(background, min_gap, min_size):
    """(inici, fi) dels trams de contingut, units si el fons que els separa és més curt que min_gap."""
    runs = []
    start = None
    for i, is_background in enumerate(background):
        if not is_background and start is None:
            start = i
        elif is_background and start is not None:
            runs.append([start, i])
            start = None
    if start is not None:
        runs.append([start, len(background)])
    merged = []
    for run in runs:
        if merged and run[0] - merged[-1][1] < min_gap:
            merged[-1][1] = run[1]
        else:
            merged.append(run)
    return [(a, b) for a, b in merged if b - a >= min_size]


def _card_segments(image):
    """
    Targetes d'una imatge PIL, separades pel fons buit: (eix, [(left, top, right, bottom), ...])
    en coordenades de la imatge, o None si no hi ha dues o més zones de contingut.
    """
    import numpy as np
    from PIL import Image

    gray = image.convert('L')
    scale = min(1.0, SEGMENT_ANALYSIS_SIDE / max(gray.size))
    if scale < 1.0:
        gray = gray.resize((round(gray.width * scale), round(gray.height * scale)), Image.BILINEAR)
    array = np.asarray(gray, dtype=float)
    height, width = array.shape

    for axis, length in (('y', height), ('x', width)):
        flags = _background_flags(array, 1 if axis == 'y' else 0)
        runs = _content_runs(flags, max(2, length * SEGMENT_MIN_GAP_FRACTION), length * SEGMENT_MIN_SIZE_FRACTION)
        if len(runs) < 2:
            continue
        rects = []
        for a, b in runs:
            sub = array[a:b, :] if axis == 'y' else array[:, a:b]
            other = _background_flags(sub, 0 if axis == 'y' else 1)
            content = [i for i, is_background in enumerate(other) if not is_background]
            if not content:
                continue
            c0, c1 = content[0], content[-1] + 1
            rects.append((c0, a, c1, b) if axis == 'y' else (a, c0, b, c1))
        if len(rects) < 2:
            continue
        pad_x, pad_y = width * SEGMENT_MARGIN, height * SEGMENT_MARGIN
        return axis, [
            (max(l - pad_x, 0) / scale, max(t - pad_y, 0) / scale,
             min(r + pad_x, width) / scale, min(bt + pad_y, height) / scale)
            for l, t, r, bt in rects
        ]
    return None


def _content_bounds(image):
    """
    Caixa (left, top, right, bottom) del contingut d'una imatge PIL, sense el fons buit de les
    vores (la targeta), en coordenades de la imatge; None si no es pot determinar.
    """
    import numpy as np
    from PIL import Image

    gray = image.convert('L')
    scale = min(1.0, SEGMENT_ANALYSIS_SIDE / max(gray.size))
    if scale < 1.0:
        gray = gray.resize((round(gray.width * scale), round(gray.height * scale)), Image.BILINEAR)
    array = np.asarray(gray, dtype=float)
    rows = [i for i, is_background in enumerate(_background_flags(array, 1)) if not is_background]
    cols = [i for i, is_background in enumerate(_background_flags(array, 0)) if not is_background]
    if not rows or not cols:
        return None
    return (cols[0] / scale, rows[0] / scale, (cols[-1] + 1) / scale, (rows[-1] + 1) / scale)


def _regions_from_segments(words, segments):
    """
    Regions quan la imatge té diverses targetes separades: cada targeta pel seu compte. Un revers
    es tapa sencer (tota la targeta). None si cap targeta no és un davant ni un revers confirmat.
    """
    axis, rects = segments
    groups = [
        [w for w in words if r[0] <= w.center_x <= r[2] and r[1] <= w.center_y <= r[3]]
        for r in rects
    ]
    infos = [_classify(g) if g else (False, False, 0, 0, False) for g in groups]
    fronts = [i for i, info in enumerate(infos) if info[0] and not info[1]]
    backs = [i for i, info in enumerate(infos) if info[1]]
    _log("targetes per la imatge (eix %s): %s; davants=%s, revers=%s", axis, len(rects), fronts, backs)
    if not fronts and not backs:
        return None

    regions = []
    for i, rect in enumerate(rects):
        if i in fronts:
            regions += _front_regions(groups[i])
        elif i in backs:
            _log("targeta %s: REVERS confirmat -> es tapa sencera %s", i, tuple(round(v) for v in rect))
            regions.append(rect)
        elif fronts:
            ref = rects[fronts[0]]
            size, ref_size = ((rect[2] - rect[0]), (ref[2] - ref[0])) if axis == 'y' else ((rect[3] - rect[1]), (ref[3] - ref[1]))
            ratio = size / ref_size if ref_size else 0
            if len(groups[i]) <= MAX_WORDS_ON_CARD and COMPANION_SIZE_RATIO[0] <= ratio <= COMPANION_SIZE_RATIO[1]:
                _log("targeta %s: acompanya un davant i en fa una mida semblant (%.2f): es considera el REVERS i es tapa sencera %s",
                     i, ratio, tuple(round(v) for v in rect))
                regions.append(rect)
            else:
                _log("targeta %s: no sembla el revers (mida relativa %.2f, %s paraules): no es toca", i, ratio, len(groups[i]))
        else:
            _log("targeta %s: sense evidència de DNI: no es toca", i)
    return regions


def _candidate_splits(words):
    """
    Divisions possibles de les paraules en dues targetes: per cada zona buida (horitzontal o
    vertical) entre paraules, (grup d'abans, grup de després, eix, punt mig), de la zona més
    gran a la més petita.
    """
    heights = sorted(w.height for w in words)
    min_gap = max(8, heights[len(heights) // 2] * SPLIT_MIN_GAP_FACTOR)
    candidates = []
    for axis in ('y', 'x'):
        start = (lambda w: w.top) if axis == 'y' else (lambda w: w.left)
        end = (lambda w: w.bottom) if axis == 'y' else (lambda w: w.right)
        ordered = sorted(words, key=start)
        reach = end(ordered[0])
        for i in range(1, len(ordered)):
            gap = start(ordered[i]) - reach
            if gap > min_gap:
                candidates.append((gap, ordered[:i], ordered[i:], axis, reach + gap / 2))
            reach = max(reach, end(ordered[i]))
    candidates.sort(key=lambda c: c[0], reverse=True)
    return [c[1:] for c in candidates]


def _split_front_and_back(words, image_size=None):
    """
    Regions d'una imatge amb el davant i el revers junts: es busca una divisió en dues targetes
    on un costat sigui un davant i l'altre un revers; cada targeta es tracta pel seu compte.
    El revers és tota la part de la imatge que queda del seu costat de la divisió (l'OCR mai no
    llegeix tota la targeta). None si no hi ha cap divisió així.
    """
    for before, after, axis, mid in _candidate_splits(words):
        front_a, back_a = _classify(before)[:2]
        front_b, back_b = _classify(after)[:2]
        if front_a and not back_a and back_b and not front_b:
            front_words, back_words, back_after = before, after, True
        elif front_b and not back_b and back_a and not front_a:
            front_words, back_words, back_after = after, before, False
        else:
            continue
        if image_size:
            width, height = image_size
            if axis == 'y':
                back = (0, mid, width, height) if back_after else (0, 0, width, mid)
            else:
                back = (mid, 0, width, height) if back_after else (0, 0, mid, height)
        else:
            back = _back_region(back_words)
        _log("targetes separades per l'eix %s a %s: davant (%s paraules) i revers (%s paraules); zona del revers=%s",
             axis, round(mid), len(front_words), len(back_words), tuple(round(v) for v in back))
        return _front_regions(front_words) + [back]
    return None


def detect_dni_regions(words, image_size=None, segments=None, bounds=None):
    """
    Zones (left, top, right, bottom, en píxels) que s'han d'emmascarar si les paraules són d'un
    DNI espanyol; llista buida si no ho és. Una imatge pot portar el davant i el revers junts.
    """
    words = [w for w in words if w.text and w.text.strip()]
    if not words:
        _log("detecció: l'OCR no ha trobat cap paraula")
        return []
    if len(words) > 2 * MAX_WORDS_ON_CARD:
        _log("detecció: %s paraules (màx. %s per a dues targetes): no és un DNI", len(words), 2 * MAX_WORDS_ON_CARD)
        return []

    if segments:
        regions = _regions_from_segments(words, segments)
        if regions is not None:
            return regions

    is_front, is_back, front_hits, back_hits, mrz = _classify(words)
    _log(
        "detecció: paraules=%s, etiquetes davant=%s (mín. %s), etiquetes revers=%s (mín. %s), mrz=%s",
        len(words), front_hits, FRONT_MIN_KEYWORDS, back_hits, BACK_MIN_KEYWORDS, mrz,
    )

    if is_front and is_back:
        regions = _split_front_and_back(words, image_size)
        if regions is not None:
            return regions
        _log("detecció: sembla davant i revers junts però no s'han pogut separar: s'emmascara tot")
        region = _bounding_box(words, BACK_MARGIN)
        if bounds:
            # L'OCR no llegeix mai tot el revers: també es tapa tot el contingut de la imatge.
            region = (min(region[0], bounds[0]), min(region[1], bounds[1]), max(region[2], bounds[2]), max(region[3], bounds[3]))
        return [region]

    if len(words) > MAX_WORDS_ON_CARD:
        _log("detecció: %s paraules (màx. %s per a una targeta): no és un DNI", len(words), MAX_WORDS_ON_CARD)
        return []
    if is_back:
        _log("detecció: REVERS d'un DNI -> s'emmascara tota la targeta")
        region = _back_region(words, image_size)
        if bounds:
            # L'OCR no llegeix mai tota la targeta: es tapa també tot el que és contingut de la imatge.
            region = (min(region[0], bounds[0]), min(region[1], bounds[1]), max(region[2], bounds[2]), max(region[3], bounds[3]))
        return [region]
    if is_front:
        _log("detecció: DAVANT d'un DNI")
        return _front_regions(words)
    _log("detecció: no sembla un DNI")
    return []


# --------------------------------------------------------------------------------------
# OCR
# --------------------------------------------------------------------------------------

_ocr_lang_cache = {}


def _ocr_lang(pytesseract):
    """Idiomes d'OCR: spa+eng; si Tesseract no té `spa` instal·lat, només els que hi hagi."""
    if 'lang' not in _ocr_lang_cache:
        available = set(pytesseract.get_languages(config=''))
        wanted = [lang for lang in OCR_LANGS.split('+') if lang in available]
        _ocr_lang_cache['lang'] = '+'.join(wanted) or 'eng'
        _log("OCR: idiomes de Tesseract=%s; s'usarà '%s'", sorted(available), _ocr_lang_cache['lang'])
        if 'spa' not in available:
            _log("AVÍS: Tesseract no té l'idioma 'spa' (tesseract-ocr-spa): l'OCR llegirà pitjor els accents")
    return _ocr_lang_cache['lang']


class _Run:
    """Estat de la lectura d'un fitxer: el termini d'OCR i si ha quedat alguna part sense llegir."""

    def __init__(self):
        self.deadline = time.monotonic() + OCR_TOTAL_BUDGET_SECONDS
        self.incomplete = False
        self.ambiguous_back = False  # etiquetes de revers sense MRZ ni paraules pròpies del DNI


_run = contextvars.ContextVar('dni_masking_run', default=None)


def _remaining_seconds():
    """Segons que queden del termini del fitxer en curs (None si no n'hi ha cap de fixat)."""
    run = _run.get()
    return None if run is None else run.deadline - time.monotonic()


def _with_deadline(function):
    """Fixa un únic termini d'OCR per a tot el fitxer que tracta la funció (si no n'hi ha ja un)."""
    def wrapper(data):
        if _run.get() is not None:
            return function(data)
        token = _run.set(_Run())
        try:
            return function(data)
        finally:
            _run.reset(token)
    wrapper.__name__ = function.__name__
    wrapper.__doc__ = function.__doc__
    return wrapper


def _ocr_words(image):
    """Paraules de la imatge PIL (RGB) amb la seva caixa, amb Tesseract."""
    import pytesseract

    remaining = _remaining_seconds()
    if remaining is not None and remaining <= 1:
        _log("OCR: s'ha esgotat el termini del fitxer (%s s): no es llegeix aquesta imatge", OCR_TOTAL_BUDGET_SECONDS)
        _run.get().incomplete = True
        return []
    timeout = OCR_TIMEOUT_SECONDS if remaining is None else max(1, min(OCR_TIMEOUT_SECONDS, round(remaining)))
    data = pytesseract.image_to_data(
        image, lang=_ocr_lang(pytesseract), output_type=pytesseract.Output.DICT,
        timeout=timeout,
    )
    words = []
    for i, text in enumerate(data['text']):
        if not text or not text.strip():
            continue
        words.append(Word(text.strip(), data['left'][i], data['top'][i], data['width'][i], data['height'][i],
                          float(data['conf'][i])))
    _log("OCR: imatge %sx%s -> %s paraules", image.width, image.height, len(words))
    return words


def _orientation_score(words):
    """
    Com de convincent és que les paraules siguin d'un document d'identitat ben orientat: etiquetes
    del davant i del revers, MRZ i marcs de posició (que només es troben si el text està dret).
    """
    if not words or len(words) > 2 * MAX_WORDS_ON_CARD:
        return 0
    _, _, front_hits, back_hits, mrz = _classify(words)
    score = front_hits + back_hits + (3 if mrz else 0) + (2 if _support_number_boxes(words) else 0)
    if _front_frame(words) or _nie_front_frame(words) or _front_30_transform(words):
        score += 4
    return score


def _horizontal_fraction(words):
    """Fracció de les paraules (de 3 lletres o més) que són més amples que altes: text en horitzontal."""
    sized = [w for w in words if len(_normalize(w.text)) >= 3]
    if not sized:
        return 0.0
    return sum(1 for w in sized if w.width >= w.height * 1.2) / len(sized)


def _read_quality(words):
    """Paraules llargues llegides amb molta confiança: el text ben orientat se'n llegeix moltes més."""
    return sum(1 for w in words if len(_normalize(w.text)) >= 4 and w.conf >= 70)


def _regions_for_upright_image(image, split_cards=True):
    """
    (zones, nombre de paraules, puntuació, fracció de text horitzontal, qualitat de lectura) d'una
    imatge PIL que ja està dreta: zones a emmascarar (en les seves coordenades), paraules llegides, puntuació d'orientació
    i fracció de text en horitzontal (un text de costat dona una fracció baixa). L'OCR es fa a una mida
    reduïda si és gran.
    """
    from PIL import Image, ImageOps

    scale = 1.0
    ocr_image = image
    longest = max(image.size)
    if longest > OCR_MAX_SIDE:
        scale = OCR_MAX_SIDE / longest
    elif longest < OCR_UPSCALE_BELOW:
        scale = min(OCR_MAX_SIDE / longest, OCR_MAX_UPSCALE)
    if scale != 1.0:
        ocr_image = image.resize((round(image.width * scale), round(image.height * scale)), Image.LANCZOS)
        _log("OCR: imatge %sx%s redimensionada a %sx%s", image.width, image.height, ocr_image.width, ocr_image.height)
    segments_original = _card_segments(image) if split_cards else None
    segments = segments_original
    if segments:
        segments = (segments[0], [tuple(v * scale for v in rect) for rect in segments[1]])
    bounds = _content_bounds(image)
    if bounds:
        bounds = tuple(v * scale for v in bounds)
    ocr_image = ImageOps.autocontrast(ocr_image.convert('L'))
    words = _ocr_words(ocr_image)
    regions = detect_dni_regions(words, ocr_image.size, segments, bounds)
    if scale != 1.0:
        regions = [tuple(v / scale for v in region) for region in regions]
    score = _orientation_score(words)
    if segments_original:
        # Una targeta que ha quedat sense tractar (p. ex. un davant que l'OCR de la pàgina sencera no ha
        # llegit, perquè en un escanejat cada targeta és petita) es torna a llegir per separat, retallada.
        for rect in segments_original[1]:
            if any(rect[0] <= (r[0] + r[2]) / 2 <= rect[2] and rect[1] <= (r[1] + r[3]) / 2 <= rect[3] for r in regions):
                continue
            left, top, right, bottom = (round(v) for v in rect)
            if min(right - left, bottom - top) < MIN_IMAGE_SIDE // 2:
                continue
            _log("targeta sense tractar %s: es torna a llegir per separat", (left, top, right, bottom))
            card_regions, _, card_score, _, _ = _regions_for_upright_image(image.crop((left, top, right, bottom)), split_cards=False)
            regions += [(l + left, t + top, r + left, b + top) for l, t, r, b in card_regions]
            if card_regions:
                score = max(score, card_score)
    return regions, len(words), score, _horizontal_fraction(words), _read_quality(words)


def _rotate_quarter_turns(image, turns):
    """La imatge girada `turns` quarts de volta en sentit antihorari (0 = tal com és)."""
    return image.rotate(90 * turns, expand=True) if turns % 4 else image


def _rotate_image(image, angle):
    """
    La imatge girada `angle` graus en sentit antihorari, ampliant el llenç. Els múltiples de 90°
    són exactes; en la resta, els racons nous s'omplen amb el color de les vores de la imatge.
    """
    from PIL import Image
    import numpy as np

    if round(angle) % 90 == 0 and abs(angle - round(angle)) < 1e-6:
        return _rotate_quarter_turns(image, (round(angle) // 90) % 4)
    edge = np.concatenate([np.asarray(image)[0], np.asarray(image)[-1]]).reshape(-1, len(image.getbands()))
    fill = tuple(int(v) for v in np.median(edge, axis=0))
    return image.rotate(angle, expand=True, resample=Image.BICUBIC, fillcolor=fill)


def _unrotate_region(region, angle, width, height):
    """
    Caixa d'una zona de la imatge girada `angle` graus (antihorari, `_rotate_image`) a les
    coordenades de la imatge original, que fa `width` x `height`. Si el gir no és un múltiple de
    90°, és la caixa que envolta la zona.
    """
    radians = math.radians(angle)
    cos, sin = round(math.cos(radians), 12), round(math.sin(radians), 12)
    rotated_w = abs(width * cos) + abs(height * sin)
    rotated_h = abs(width * sin) + abs(height * cos)
    left, top, right, bottom = region
    xs, ys = [], []
    for x, y in ((left, top), (right, top), (left, bottom), (right, bottom)):
        dx, dy = x - rotated_w / 2, y - rotated_h / 2
        xs.append(width / 2 + dx * cos - dy * sin)
        ys.append(height / 2 + dx * sin + dy * cos)
    return (min(xs), min(ys), max(xs), max(ys))


def _estimate_skew(image):
    """
    Graus (antihoraris, dins ±45°) que cal girar la imatge perquè el text quedi horitzontal o vertical
    (la resta de la volta, en múltiples de 90°, es prova a part).
    Es busca l'angle on les files de la imatge de vores (text, marcs de la targeta) tenen més
    contrast entre elles (perfil de projecció).
    """
    import numpy as np
    from PIL import Image

    gray = image.convert('L')
    scale = min(1.0, SKEW_ANALYSIS_SIDE / max(gray.size))
    if scale < 1.0:
        gray = gray.resize((round(gray.width * scale), round(gray.height * scale)), Image.BILINEAR)
    array = np.asarray(gray, dtype=float)
    gradient = np.hypot(np.diff(array, axis=1)[:-1, :], np.diff(array, axis=0)[:, :-1])
    edges = (gradient >= np.percentile(gradient, 88)).astype(np.uint8) * 255
    mask = Image.fromarray(edges)

    def sharpness(angle):
        rows = np.asarray(mask.rotate(angle, resample=Image.BILINEAR), dtype=float).sum(axis=1)
        return float(np.var(rows))

    # Es mira tot el mig gir: un text de costat també té el seu pic, 90° més enllà.
    coarse = max(np.arange(-90, 90.1, 2.0), key=sharpness)
    fine = max(np.arange(coarse - 1.5, coarse + 1.6, 0.5), key=sharpness)
    return float((fine + 45) % 90 - 45)


def _find_orientation(image):
    """
    (angle, zones, puntuació) com `_find_orientation_search`; a més, si per a aquesta imatge no surt
    cap zona però hi havia etiquetes de revers dubtoses, la revisió queda incompleta (cada imatge es
    jutja per ella mateixa: una altra imatge emmascarada no n'esborra l'avís).
    """
    run = _run.get()
    if run is not None:
        run.ambiguous_back = False
    result = _find_orientation_search(image)
    if run is not None and not result[1] and run.ambiguous_back:
        run.incomplete = True
    return result


def _find_orientation_search(image):
    """
    (angle, zones, puntuació) per posar la imatge dreta i trobar-hi un DNI o NIE; l'angle és en
    graus antihoraris (`_rotate_image`) i les zones són a les coordenades de la imatge ja girada.
    La imatge es prova tal com és i, si el resultat no és clar, girada 90°, 180° i 270°; si encara
    no surt res, es mira si el text és inclinat (una foto o un escanejat tort) i es prova la
    imatge desinclinada, també en els quatre girs. Entre les orientacions amb resultat es
    descarten les que tenen el text de costat i es queda la de més puntuació i millor lectura (un
    revers o un davant girat pot semblar-ho una mica en una altra orientació). Es mira així tant
    si la rotació està etiquetada (EXIF, atribut de la pàgina del PDF) com si no.
    (0, [], 0) si no hi ha cap DNI o NIE.
    """
    regions, word_count, score, horizontal, quality = _regions_for_upright_image(image)
    if regions and score >= ORIENTATION_CONFIDENT_SCORE and horizontal >= ORIENTATION_MIN_HORIZONTAL:
        return 0, regions, score
    found = [(horizontal >= ORIENTATION_MIN_HORIZONTAL, score, quality, 0, regions)] if regions else []
    if (not regions and word_count >= UPRIGHT_MIN_WORDS and horizontal >= ORIENTATION_MIN_HORIZONTAL
            and quality >= word_count * UPRIGHT_MIN_READ_RATIO):
        return 0, [], 0  # un full amb molt text, ben orientat i ben llegit: no és una targeta

    def try_angles(base):
        for turns in (0, 1, 2, 3):
            angle = base + 90 * turns
            if angle == 0:
                continue
            if _remaining_seconds() is not None and _remaining_seconds() <= 1:
                _run.get().incomplete = True  # s'omet un gir per falta de temps: no s'ha mirat tot
                continue
            _log("orientació: es prova la imatge girada %.1f° (antihorari)", angle)
            tested = _rotate_image(image, angle)
            regions, _, score, horizontal, quality = _regions_for_upright_image(tested)
            if regions:
                found.append((horizontal >= ORIENTATION_MIN_HORIZONTAL, score, quality, -abs(base) - turns, regions, angle))
                if horizontal >= ORIENTATION_MIN_HORIZONTAL and score >= ORIENTATION_CONFIDENT_SCORE:
                    return True
        return False

    done = try_angles(0)
    if not done and not any(f[0] and f[1] >= ORIENTATION_CONFIDENT_SCORE for f in found):
        skew = _estimate_skew(image)
        _log("orientació: inclinació estimada %.1f°", skew)
        if abs(skew) >= SKEW_MIN_DEGREES:
            try_angles(skew)
    if not found:
        return 0, [], 0
    best = max(found, key=lambda f: f[:4])
    angle = best[5] if len(best) > 5 else 0
    _log("orientació: millor resultat girant la imatge %.1f° (antihorari), puntuació %s", angle, best[1])
    return angle, best[4], best[1]


# --------------------------------------------------------------------------------------
# Imatges
# --------------------------------------------------------------------------------------

@_with_deadline
def _mask_image(data):
    """Bytes de la imatge emmascarada, o None si no és un DNI o no es pot tractar."""
    from PIL import Image, ImageDraw, ImageOps

    with Image.open(io.BytesIO(data)) as probe:
        image_format = probe.format
        _log("imatge: format=%s, mida=%sx%s, fotogrames=%s",
             image_format, probe.width, probe.height, getattr(probe, 'n_frames', 1))
        if image_format not in ALLOWED_IMAGE_FORMATS or getattr(probe, 'n_frames', 1) > 1:
            _log("imatge: format no admès o amb diversos fotogrames: no es revisa")
            return None
        if probe.width * probe.height > MAX_IMAGE_PIXELS:
            _log("imatge: massa gran (> %s píxels): no es revisa", MAX_IMAGE_PIXELS)
            return None
        if max(probe.size) < MIN_IMAGE_SIDE:
            _log("imatge: massa petita (costat llarg < %s px): no es revisa", MIN_IMAGE_SIDE)
            return None
        image = ImageOps.exif_transpose(probe).convert('RGB')

    angle, regions, _ = _find_orientation(image)
    if not regions:
        _log("imatge: res a emmascarar, es deixa tal com és")
        return None
    # La imatge es desa dreta i desinclinada, tant si venia amb l'orientació etiquetada (EXIF) com si no.
    image = _rotate_image(image, angle)

    draw = ImageDraw.Draw(image)
    for left, top, right, bottom in regions:
        draw.rectangle(
            (max(left, 0), max(top, 0), min(right, image.width), min(bottom, image.height)),
            fill=(0, 0, 0),
        )
    # El document emmascarat es desa en escala de grisos, amb el nom de l'empresa com a marca d'aigua.
    image = _apply_watermark(image.convert('L'), _watermark_text())
    output = io.BytesIO()
    save_kwargs = {'quality': 95} if image_format == 'JPEG' else {}
    image.save(output, format=image_format, **save_kwargs)
    _log("imatge: EMMASCARADA (%s zones, %s bytes)", len(regions), len(output.getvalue()))
    return output.getvalue()


# --------------------------------------------------------------------------------------
# PDFs
# --------------------------------------------------------------------------------------

def _safe_render_dpi(width_pt, height_pt, dpi):
    """Resolució (≤ dpi) amb què una àrea de `width_pt` x `height_pt` punts no passa de MAX_RENDER_PIXELS;
    None si per això caldria baixar de MIN_USEFUL_RENDER_DPI."""
    pixels = (width_pt * dpi / 72) * (height_pt * dpi / 72)
    if pixels <= MAX_RENDER_PIXELS:
        return dpi
    reduced = int(dpi * math.sqrt(MAX_RENDER_PIXELS / pixels))
    return reduced if reduced >= MIN_USEFUL_RENDER_DPI else None


def _page_image_rects(page):
    """(caixa, resolució en dpi) de les imatges grans de la pàgina; la caixa és en les coordenades de la
    pàgina girada, la que es veu."""
    import fitz

    page_area = page.rect.width * page.rect.height
    if page_area <= 0:
        return []
    rects = []
    for info in page.get_image_info():
        # `bbox` és de la pàgina sense girar; el que es veu (i es renderitza) és la pàgina girada.
        rect = (fitz.Rect(info['bbox']) * page.rotation_matrix).normalize() & page.rect
        if rect.is_empty or rect.width * rect.height / page_area < PDF_MIN_IMAGE_COVERAGE:
            continue
        # Resolució pròpia de la imatge (píxels per polsada a la pàgina): es renderitza a aquesta i no
        # més, perquè ampliar-la abans de l'OCR la deixa borrosa i es llegeix pitjor.
        longest_pt = max(rect.width, rect.height)
        native_px = max(info.get('width') or 0, info.get('height') or 0)
        dpi = PDF_RENDER_DPI
        if native_px and longest_pt > 0:
            dpi = min(PDF_RENDER_DPI, max(PDF_MIN_RENDER_DPI, round(native_px * 72 / longest_pt)))
        rects.append((rect, dpi))
    rects.sort(key=lambda r: r[0].width * r[0].height, reverse=True)
    return rects[:PDF_MAX_IMAGES_PER_PAGE]


WATERMARK_ANGLE = 30
WATERMARK_GRAY = 128
WATERMARK_ALPHA = 110  # 0-255
WATERMARK_FONT_PATHS = (
    '/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf',
    '/usr/share/fonts/dejavu/DejaVuSans.ttf',
    '/usr/share/fonts/TTF/DejaVuSans.ttf',
)


def _watermark_font(size, text):
    """(tipus de lletra, text): amb accents si hi ha una lletra TrueType; si no, text sense accents."""
    from PIL import ImageFont

    for path in WATERMARK_FONT_PATHS:
        try:
            return ImageFont.truetype(path, size), text
        except OSError:
            continue
    plain = unicodedata.normalize('NFKD', text).encode('ascii', 'ignore').decode('ascii')
    return ImageFont.load_default(size=size), plain


def _normalize_vat(value):
    return re.sub(r'[^0-9A-Z]', '', (value or '').upper())


def _main_company():
    """
    Empresa principal. Si existeix el ConfigProject `main_company_token` (NIF de l'empresa
    principal), s'agafa l'empresa amb aquest NIF; si no quadra amb cap empresa, no se'n tria
    cap (millor sense marca que amb el nom d'una altra empresa). Sense aquest ConfigProject,
    l'empresa de l'id més baix.
    """
    from coredata.models import ConfigProject
    from service.models import Company

    config = ConfigProject.objects.filter(token='main_company_token').first()
    config_vat = _normalize_vat(config.value) if config else ''
    if not config_vat:
        return Company.objects.order_by('id').first()
    for company in Company.objects.exclude(vat__isnull=True).exclude(vat=''):
        if _normalize_vat(company.vat) == config_vat:
            return company
    _log("marca d'aigua: el NIF de main_company_token no coincideix amb cap empresa; no es posa marca")
    return None


# Text de la marca d'aigua, en l'idioma configurat a l'app (settings.LANGUAGE).
WATERMARK_TEXTS = {
    'ca': 'Document per a ús exclusiu de {company}',
    'es': 'Documento para uso exclusivo de {company}',
    'gl': 'Documento para uso exclusivo de {company}',
    'en': 'Document for {company} use only',
}


def _watermark_text():
    """Text de la marca d'aigua amb el nom de l'empresa principal, o None si no se'n pot obtenir cap."""
    from django.conf import settings

    try:
        company = _main_company()
        name = ((company.name or company.alias) if company else '') or ''
        name = ' '.join(name.split())
        if not name:
            return None
        language = getattr(settings, 'LANGUAGE', None) or getattr(settings, 'LANGUAGE_CODE', None)
        return WATERMARK_TEXTS.get(language, WATERMARK_TEXTS['ca']).format(company=name)
    except Exception as exc:
        _log("marca d'aigua: no s'ha pogut obtenir el nom de l'empresa (%s)", exc)
        return None


def _apply_watermark(image, text):
    """
    Imatge en escala de grisos amb el text repetit en diagonal, semitransparent, per tota la
    superfície (no es pot retallar). Si falla, retorna la imatge sense marca.
    """
    from PIL import Image, ImageDraw

    if not text:
        return image
    try:
        width, height = image.size
        font, text = _watermark_font(max(12, round(min(width, height) / 22)), text)
        left, top, right, bottom = font.getbbox(text)
        text_w, text_h = right - left, bottom - top
        diagonal = math.ceil(math.hypot(width, height))
        layer = Image.new('L', (diagonal, diagonal), 0)
        draw = ImageDraw.Draw(layer)
        step_x, step_y = int(text_w * 1.4), int(text_h * 4)
        for row, y in enumerate(range(0, diagonal, step_y)):
            for x in range(-(step_x // 2) * (row % 2), diagonal, step_x):
                draw.text((x, y), text, fill=WATERMARK_ALPHA, font=font)
        layer = layer.rotate(WATERMARK_ANGLE, resample=Image.BICUBIC)
        offset_x, offset_y = (diagonal - width) // 2, (diagonal - height) // 2
        mask = layer.crop((offset_x, offset_y, offset_x + width, offset_y + height))
        return Image.composite(Image.new('L', image.size, WATERMARK_GRAY), image, mask)
    except Exception as exc:
        _log("marca d'aigua: no s'ha pogut aplicar (%s)", exc)
        return image


def _grayscale_pdf(document, page_turns, watermark=None):
    """
    Bytes d'un PDF nou on les pàgines emmascarades (`page_turns`: número de pàgina -> quarts de
    volta antihoraris per posar-la dreta) són una imatge en escala de grisos de la pàgina, ja
    dreta i amb la marca d'aigua; la resta de pàgines es copien tal com són.
    """
    import fitz
    from PIL import Image

    output = fitz.open()
    try:
        for number in range(document.page_count):
            page = document[number]
            if number not in page_turns:
                output.insert_pdf(document, from_page=number, to_page=number)
                continue
            dpi = _safe_render_dpi(page.rect.width, page.rect.height, PDF_RENDER_DPI)
            if dpi is None:
                # Massa gran per renderitzar-la: es copia la pàgina (ja redactada) sense passar-la a grisos.
                _log("pdf: la pàgina %s és massa gran per renderitzar-la: es copia sense passar-la a grisos", number + 1)
                _run.get().incomplete = True
                output.insert_pdf(document, from_page=number, to_page=number)
                continue
            pixmap = page.get_pixmap(dpi=dpi, colorspace=fitz.csGRAY, alpha=False)
            gray = _rotate_quarter_turns(Image.frombytes('L', (pixmap.width, pixmap.height), pixmap.samples), page_turns[number])
            width, height = (page.rect.height, page.rect.width) if page_turns[number] % 2 else (page.rect.width, page.rect.height)
            new_page = output.new_page(width=width, height=height)
            buffer = io.BytesIO()
            _apply_watermark(gray, watermark).save(buffer, format='JPEG', quality=90)
            new_page.insert_image(new_page.rect, stream=buffer.getvalue())
        return output.tobytes(garbage=3, deflate=True)
    finally:
        output.close()


@_with_deadline
def _mask_pdf(data):
    """Bytes del PDF amb les zones del DNI redactades, o None si no n'hi ha cap."""
    import fitz
    from PIL import Image

    document = fitz.open(stream=data, filetype='pdf')
    try:
        _log("pdf: %s pàgines, xifrat=%s", document.page_count, bool(document.needs_pass))
        if document.needs_pass or document.page_count == 0 or document.page_count > MAX_PDF_PAGES:
            _log("pdf: xifrat, buit o amb més de %s pàgines: no es revisa", MAX_PDF_PAGES)
            return None

        redacted_pages = {}
        for page in document:
            image_rects = _page_image_rects(page)
            if not image_rects:
                _log("pdf: pàgina %s sense imatges grans (no és un escanejat): no es revisa", page.number + 1)
                continue
            _log("pdf: pàgina %s amb %s imatge/s gran/s, cadascuna es passa per l'OCR", page.number + 1, len(image_rects))
            page_redacted = False
            page_turns = []
            for image_rect, image_dpi in image_rects:
                image_dpi = _safe_render_dpi(image_rect.width, image_rect.height, image_dpi)
                if image_dpi is None:
                    _log("pdf: una imatge de la pàgina %s és massa gran per renderitzar-la: no es revisa", page.number + 1)
                    _run.get().incomplete = True
                    continue
                to_points = 72 / image_dpi
                # Cada imatge (p. ex. el davant i el revers com a dues imatges) es llegeix per separat.
                pixmap = page.get_pixmap(dpi=image_dpi, clip=image_rect)
                image = Image.frombytes('RGB', (pixmap.width, pixmap.height), pixmap.samples)
                angle, regions, score = _find_orientation(image)
                if regions:
                    page_turns.append((score, round(angle / 90) % 4))
                for region in regions:
                    # Les zones són de la imatge ja girada: es porten a la imatge tal com surt a la pàgina.
                    left, top, right, bottom = _unrotate_region(region, angle, image.width, image.height)
                    rect = fitz.Rect(
                        image_rect.x0 + left * to_points, image_rect.y0 + top * to_points,
                        image_rect.x0 + right * to_points, image_rect.y0 + bottom * to_points,
                    ) & image_rect
                    # Les coordenades són de la pàgina girada; la redacció, de la no girada.
                    rect = (rect * page.derotation_matrix).normalize()
                    page.add_redact_annot(rect, fill=(0, 0, 0))
                    page_redacted = True
            if page_redacted:
                page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_PIXELS)
                # La pàgina es deixa dreta segons la targeta que s'ha reconegut amb més seguretat.
                redacted_pages[page.number] = max(page_turns)[1]  # el gir de la targeta més clara

        if not redacted_pages:
            _log("pdf: res a emmascarar, es deixa tal com és")
            return None
        _log("pdf: EMMASCARAT (%s pàgines redactades)", len(redacted_pages))
        return _grayscale_pdf(document, redacted_pages, _watermark_text())
    finally:
        document.close()


# --------------------------------------------------------------------------------------
# Punt d'entrada
# --------------------------------------------------------------------------------------

# Capçaleres dels formats que es miren; la resta de fitxers (CSV, Excel, XML...) ni es llegeixen.
_MAGIC_PREFIXES = (b'%PDF-', b'\xff\xd8\xff', b'\x89PNG\r\n\x1a\n', b'BM', b'II*\x00', b'MM\x00*')


def _looks_reviewable(head):
    return head.startswith(_MAGIC_PREFIXES) or (head[:4] == b'RIFF' and head[8:12] == b'WEBP')


def _mark_checked(file, unverified=False):
    """
    Marca el fitxer com a ja revisat, perquè no es torni a passar per l'OCR. `unverified`: la
    revisió ha fallat o no ha pogut acabar, i no es pot assegurar que el fitxer no tingui un DNI.
    """
    try:
        file._dni_checked = True
        if unverified:
            file._dni_unverified = True
    except AttributeError:
        pass
    return file


def mask_dni_in_upload(file, source='upload_document'):
    """
    Retorna el fitxer pujat, o un fitxer nou (BytesIO) amb el DNI emmascarat. El fitxer que es
    retorna sempre està al principi i queda marcat com a revisat (`_dni_checked`): una segona
    crida amb el mateix fitxer no fa res. Mai no llença cap excepció: si alguna cosa falla, es
    retorna el fitxer original, marcat com a no verificat (`_dni_unverified`), igual que si la
    lectura s'ha quedat sense temps abans de mirar-ho tot.
    """
    _log("[%s] fitxer rebut (tipus=%s, mida=%s)", source, getattr(file, 'content_type', None), getattr(file, 'size', None))
    if getattr(file, '_dni_checked', False):
        _log("[%s] ja revisat abans: no es torna a revisar", source)
        return file
    token = _run.set(_Run())
    try:
        if not is_dni_masking_enabled():
            _log("[%s] funció DESACTIVADA (ConfigProject %s és buit o 'false'): no es revisa", source, DNI_MASKING_ENABLED_TOKEN)
            return file

        file.seek(0)
        head = file.read(16)
        file.seek(0)
        if not _looks_reviewable(head):
            _log("[%s] no és ni imatge ni PDF: no es revisa", source)
            return _mark_checked(file)

        data = file.read(MAX_FILE_BYTES + 1)
        file.seek(0)
        if not data or len(data) > MAX_FILE_BYTES:
            _log("[%s] fitxer buit o més gran de %s bytes: no es revisa", source, MAX_FILE_BYTES)
            return _mark_checked(file)

        if data.startswith(b'%PDF-') and b'/ByteRange' in data:
            # PDF amb signatura digital: canviar-lo invalidaria la signatura, i l'original s'ha de conservar.
            _log("[%s] PDF amb signatura digital: no es toca", source)
            return _mark_checked(file)

        masked = _mask_pdf(data) if data.startswith(b'%PDF-') else _mask_image(data)
        # Un revers dubtós (etiquetes sense MRZ) que no s'ha tapat: no es pot assegurar que no ho sigui.
        incomplete = _run.get().incomplete
        if masked is None:
            _log("[%s] resultat: fitxer sense canvis%s", source, " (lectura incompleta)" if incomplete else "")
            return _mark_checked(file, unverified=incomplete)
        _log("[%s] resultat: fitxer EMMASCARAT%s", source, " (lectura incompleta)" if incomplete else "")
        return _mark_checked(io.BytesIO(masked), unverified=incomplete)
    except ImportError as exc:
        _log("[%s] ERROR: falta una llibreria (%s); pytesseract instal·lat? El fitxer es desa sense revisar", source, exc.name)
    except Exception as exc:
        # Inclou TesseractNotFoundError, fitxers malformats i el temps d'OCR esgotat.
        _log("[%s] ERROR %s: %s. El fitxer es desa sense revisar", source, type(exc).__name__, exc)
        traceback.print_exc()
    finally:
        _run.reset(token)
    try:
        file.seek(0)
    except Exception:
        pass
    return _mark_checked(file, unverified=True)


# Noms i tipus que fan pensar en un document d'identitat. «dni» s'accepta dins d'una paraula
# («fotodni»); «nif» i «nie» només com a paraula pròpia, perquè surten dins de paraules
# normals («unifamiliar», «especificació», «Genie»).
_IDENTITY_TEXT_RE = re.compile(r'dni|(?<![a-z])(?:nif|nie)(?![a-z])', re.IGNORECASE)


def mentions_identity_document(text):
    """Si el text (nom de fitxer, token o nom d'un tipus de document) fa referència a un DNI, NIF o NIE."""
    return bool(text) and bool(_IDENTITY_TEXT_RE.search(unicodedata.normalize('NFKD', str(text))))


def mask_uploaded_file(uploaded, source='pujada'):
    """
    `mask_dni_in_upload` d'un fitxer pujat, retornat sempre com a fitxer pujat (nom i tipus conservats).
    Si el fitxer ja s'ha revisat (`_dni_checked`) es retorna tal qual. El resultat porta `_dni_checked`,
    `_dni_masked` (s'ha tapat alguna cosa) i `_dni_unverified` (la revisió no ha pogut acabar).
    """
    masked = mask_dni_in_upload(uploaded, source=source)
    if masked is uploaded:
        return uploaded
    from django.core.files.uploadedfile import InMemoryUploadedFile

    content = masked.getvalue()
    result = InMemoryUploadedFile(
        file=masked,
        field_name=getattr(uploaded, 'field_name', None),
        name=uploaded.name,
        content_type=uploaded.content_type,
        size=len(content),
        charset=getattr(uploaded, 'charset', None),
        content_type_extra=getattr(uploaded, 'content_type_extra', None),
    )
    result._dni_checked = True
    result._dni_masked = True
    result._dni_unverified = getattr(masked, '_dni_unverified', False)
    try:
        uploaded.close()
    except Exception:
        pass
    return result

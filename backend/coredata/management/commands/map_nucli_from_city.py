from collections import Counter
import re
import unicodedata

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from coredata.models import Address, City
from coredata.utils.address_utils import normalize_nucli

BATCH_SIZE = 1000
CITY_PATTERN = re.compile(r"^([^()]+) \(([^()]+)\)$")
GROUP_FIELDS = (
    "street_id", "street_number_id", "postal_code", "floor", "door", "stair",
    "building", "address_extra", "country_id", "province_id",
)


def fold(value):
    """Text sense majúscules ni accents, per comparar noms."""
    decomposed = unicodedata.normalize("NFKD", value or "")
    return "".join(c for c in decomposed if not unicodedata.combining(c)).casefold().strip()


class Command(BaseCommand):
    help = (
        "Passa el nom de les poblacions «NOM (MUNICIPI)» al nucli de les adreces i les assigna a la "
        "població del municipi (sense parèntesis). Només toca Address (i Exploitation.nucli_default "
        "si es demana). Recalcula address_search de totes les adreces que canvien. "
        "Sense --dry-run escriu."
    )

    def add_arguments(self, parser):
        parser.add_argument("--municipality", required=True, help="Nom del municipi (sense majúscules ni accents)")
        parser.add_argument("--legacy-nucli", default=None, help="Valor fix antic de nucli que s'ha de buidar")
        parser.add_argument(
            "--clear-exploitation-default", action="store_true",
            help="Buida Exploitation.nucli_default si coincideix amb --legacy-nucli",
        )
        parser.add_argument("--dry-run", action="store_true", help="No escriu res, només mostra l'informe")

    def handle(self, *args, **options):
        municipality = options["municipality"].strip()
        legacy = normalize_nucli(options["legacy_nucli"])
        dry_run = options["dry_run"]
        clear_default = options["clear_exploitation_default"]
        key = fold(municipality)

        if clear_default and not legacy:
            raise CommandError("--clear-exploitation-default necessita --legacy-nucli.")

        # Poblacions: les de forma «NOM (MUNICIPI)» i la de destí (el municipi, sense parèntesis)
        cities = {c["id"]: c for c in City.objects.values("id", "name", "province_id")}
        parsed, targets = {}, []
        for c in cities.values():
            name = c["name"] or ""
            m = CITY_PATTERN.match(name)
            if m:
                parsed[c["id"]] = (m.group(1).strip(), fold(m.group(2)))
            elif "(" not in name and ")" not in name and fold(name) == key:
                targets.append(c)
        if len(targets) != 1:
            raise CommandError(f"Població de destí: n'hi ha {len(targets)} (en calia 1). No es fa res.")
        target = targets[0]
        provinces = {cities[i]["province_id"] for i, (_, mun) in parsed.items() if mun == key}
        if provinces and provinces != {target["province_id"]}:
            raise CommandError("Les poblacions d'origen no són de la província de la destí. No es fa res.")

        stats, variants, other = Counter(), Counter(), Counter()
        new_nuclis, changes = set(), []
        before, after = Counter(), Counter()
        rows = Address.objects.order_by("id").values("id", "city_id", "nucli", *GROUP_FIELDS)
        for r in rows.iterator(chunk_size=2000):
            stats["total"] += 1
            city_id, old = r["city_id"], normalize_nucli(r["nucli"])
            new_city, new_nucli = city_id, r["nucli"]
            info = parsed.get(city_id)
            if info and info[1] == key:
                name = normalize_nucli(info[0])
                variants[info[0]] += 1
                new_city = target["id"]
                if name:
                    new_nucli = name
                    new_nuclis.add(name)
                else:
                    stats["per_revisar"] += 1
            elif info:
                other[cities[city_id]["name"]] += 1
            elif legacy and old == legacy:
                new_nucli = None
            base = tuple(r[f] for f in GROUP_FIELDS)
            before[(base, city_id, old)] += 1
            after[(base, new_city, normalize_nucli(new_nucli))] += 1
            if new_city == city_id and new_nucli == r["nucli"]:
                stats["ja_correctes"] += 1
                continue
            changes.append((r["id"], new_city, new_nucli))

        new_dups = sum(1 for k, n in after.items() if n > 1 and before.get(k, 0) < 2)
        w = self.stdout.write
        w(f"Mode: {'SIMULACRE' if dry_run else 'APLICAR'} | municipi: {municipality} | població destí id={target['id']}")
        w(f"Total adreces: {stats['total']} | canvien: {len(changes)} | ja correctes: {stats['ja_correctes']}")
        w(f"Nuclis nous distints: {len(new_nuclis)} | per revisar (nom buit): {stats['per_revisar']}")
        w(f"Grups amb duplicats: {sum(1 for n in before.values() if n > 1)} -> "
          f"{sum(1 for n in after.values() if n > 1)} (nous: {new_dups})")
        if other:
            w("Poblacions d'un altre municipi (no es toquen, per revisar):")
            for n, c in sorted(other.items()):
                w(f"  {n}: {c}")
        odd = {v: n for v, n in variants.items() if any(not (ch.isalnum() or ch == " ") for ch in v)}
        w(f"Noms amb caràcters no alfanumèrics: {len(odd)} variants")
        for v, n in sorted(odd.items()):
            w(f"  {v!r}: {n}")

        # Al simulacre només es comprova el recàlcul d'address_search en una mostra
        sample = changes[:300] if dry_run else changes
        city_cache = {target["id"]: City.objects.get(pk=target["id"])}
        done = 0
        for i in range(0, len(sample), BATCH_SIZE):
            batch = sample[i:i + BATCH_SIZE]
            objs = {
                a.pk: a for a in Address.objects.filter(pk__in=[c[0] for c in batch])
                .select_related("street", "street__type", "street_number", "city", "country")
            }
            with transaction.atomic():
                for pk, city_id, nucli in batch:
                    if city_id not in city_cache:
                        city_cache[city_id] = City.objects.get(pk=city_id)
                    obj = objs[pk]
                    obj.city, obj.nucli = city_cache[city_id], nucli
                    search = str(obj).strip()[:255]
                    if not dry_run:
                        # update(): no toca updated_at ni dispara save()
                        done += Address.objects.filter(pk=pk).update(
                            city=obj.city, nucli=nucli, address_search=search)

        if dry_run:
            w(self.style.WARNING(
                f"Simulacre: recàlcul d'address_search comprovat en {len(sample)} adreces. No s'ha escrit res."))
            return
        w(self.style.SUCCESS(f"Adreces actualitzades: {done}"))
        if clear_default:
            from service.models import Exploitation
            n = Exploitation.objects.filter(nucli_default=legacy).update(nucli_default="")
            w(self.style.SUCCESS(f"Explotacions amb nucli per defecte buidat: {n}"))

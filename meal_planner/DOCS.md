# Jídelníček – dokumentace

Plánovač vysokoproteinových jídel pro dvě osoby. Plánuje týden (snídaně, 2 svačiny, oběd, večeře),
vaří do zásoby ve dny, kdy máte čas, sestaví nákupní seznam pro Rohlik.cz a posílá dnešní jídla
do Home Assistantu jako senzory.

## Instalace

1. V Home Assistantu otevřete **Nastavení → Doplňky → Obchod s doplňky → ⋮ → Repozitáře**
   a přidejte `https://github.com/VojtechFarek/HA-Meal-Planner`.
2. Nainstalujte doplněk **Jídelníček**.
3. Na záložce **Konfigurace** vyplňte (vše je nepovinné):

   | Volba | Význam |
   |---|---|
   | `llm_provider` | `openai` nebo `mistral` |
   | `llm_api_key` | API klíč. Prázdný = bez AI: plánuje se jen z kuchařky, tlačítka AI jsou skrytá. |
   | `llm_model` | Prázdný = výchozí model (`gpt-4o-mini`, `mistral-small-latest`). |
   | `log_level` | Podrobnost logu. |

4. Spusťte doplněk a otevřete **Jídelníček** v postranním panelu.
5. V **Nastavení** doplňku vyplňte osoby (jméno, denní cíl bílkovin, velikost porce), dny, kdy vaříte,
   pracovní dny a co nejíte.

Data (recepty, plán, fotky, objednávky) jsou v `/data` doplňku a zálohují se spolu s Home Assistantem.

## Senzory

Doplněk sám vytváří tyto entity (není potřeba nic nastavovat):

| Entita | Stav | Hlavní atributy |
|---|---|---|
| `sensor.meal_planner_today_breakfast` | název receptu nebo `Nic naplánováno` | `protein_by_person`, `prep_mins`, `cook_mins`, `is_leftover`, `ingredients`, `ingress_url` |
| `sensor.meal_planner_today_snack_am` | 〃 | 〃 |
| `sensor.meal_planner_today_lunch` | 〃 | 〃 |
| `sensor.meal_planner_today_snack_pm` | 〃 | 〃 |
| `sensor.meal_planner_today_dinner` | 〃 | 〃 |
| `sensor.meal_planner_tomorrow_prep` | `Žádná` nebo úkony oddělené ` / ` | `items` (úkon, recept, jídlo) |
| `sensor.meal_planner_protein_<osoba>` | plánované bílkoviny dnes (g) | `target_g`, `percent`, `status` |

`<osoba>` je jméno bez diakritiky a mezer, např. `osoba_1` nebo `jana`. Po přejmenování osoby vznikne
nová entita a stará zmizí po příštím restartu Home Assistantu.

Senzory se aktualizují po spuštění doplňku, do 5 sekund po každé změně plánu, ve 00:01
a každých 10 minut. **Po restartu Home Assistantu se objeví nejpozději do 10 minut**
(Home Assistant si takto vytvořené entity mezi restarty nepamatuje).

Postup receptu v senzorech není (Home Assistant by ukládal příliš velká data). Atribut `ingress_url`
vede do doplňku.

## Karta „Dnešní jídla“

Na nástěnce přidejte kartu **Markdown** a vložte:

```yaml
type: markdown
title: Dnešní jídla
content: >-
  {% set jidla = [
    ('Snídaně', 'sensor.meal_planner_today_breakfast'),
    ('Svačina', 'sensor.meal_planner_today_snack_am'),
    ('Oběd', 'sensor.meal_planner_today_lunch'),
    ('Svačina', 'sensor.meal_planner_today_snack_pm'),
    ('Večeře', 'sensor.meal_planner_today_dinner'),
  ] %}
  {% for nazev, entita in jidla %}
  **{{ nazev }}:** {{ states(entita) }}{% if state_attr(entita, 'is_leftover') %} _(zbytky)_{% endif %}
  {% endfor %}

  **Bílkoviny dnes**
  {% for s in states.sensor if s.entity_id.startswith('sensor.meal_planner_protein_') %}
  - {{ s.attributes.friendly_name | replace('Bílkoviny dnes: ', '') }}: {{ s.state }} / {{ s.attributes.target_g }} g ({{ s.attributes.percent }} %)
  {% endfor %}

  {% if states('sensor.meal_planner_tomorrow_prep') not in ['Žádná', 'unknown', 'unavailable'] %}
  **Na zítra připravit:** {{ states('sensor.meal_planner_tomorrow_prep') }}
  {% endif %}

  [Otevřít jídelníček]({{ state_attr('sensor.meal_planner_today_lunch', 'ingress_url') }})
```

## Automatizace: upozornění na přípravu na zítřek

Ve 20:00 pošle do mobilu, co je potřeba připravit (rozmrazit, namočit, naložit). Nahraďte
`notify.mobile_app_vas_telefon` svou službou z aplikace Home Assistant.

```yaml
alias: Jídelníček – příprava na zítřek
triggers:
  - trigger: time
    at: "20:00:00"
conditions:
  - condition: template
    value_template: >-
      {{ states('sensor.meal_planner_tomorrow_prep') not in ['Žádná', 'unknown', 'unavailable'] }}
actions:
  - action: notify.mobile_app_vas_telefon
    data:
      title: Příprava na zítřek
      message: "{{ states('sensor.meal_planner_tomorrow_prep') }}"
mode: single
```

## Jak plánovač funguje (krátce)

- **Naplánovat týden** doplní jen prázdná jídla. Ve **vařící dny** vaří větší várky a v ostatní dny
  dá **zbytky** (nejvýše 3 dny staré). Když zbytky nejsou, dá rychlé jídlo.
- V **pracovní dny** dává jen snídaně, které jde vzít s sebou.
- **Snídaně a svačiny** nechává stejné několik dní po sobě (výchozí 3), protože se kupují na víc dní.
  Nová začne i o víkendu. Počet dní změníte v Nastavení → Plánování (1 = každý den jiná).
- Recept může sloužit **víc jídlům**: v editoru zaškrtněte „Hodí se také jako“ (třeba jogurt
  s cereáliemi jako snídaně i svačina) a plánovač ho nabídne i tam.
- **Večeře** může být teplé hlavní jídlo, nebo **lehká / studená** (sendvič, vajíčka na chlebu, wrap,
  salát). Přepíná se v Nastavení → Vaření a chutě. U lehkých večeří se vaří jen obědy a víc bílkovin
  připadne na oběd. Kolik gramů má mít které jídlo, ukazuje Nastavení → Plánování.
- Hlídá limit vaření z **čerstvého masa a ryb** za týden (lednice), neopakuje hlavní jídlo
  do 7 dnů a vynechá recepty se surovinami, které nejíte.
- S AI navrhne i nové recepty. Uloží se jako **koncept**, a pokud ho do 14 dnů neuložíte
  do kuchařky a není v plánu, smaže se.
- **Nákup** sečte suroviny vybraných dnů, vynechá základní suroviny a co máte doma a připíše
  oblíbené značky. **Zkopírovat pro Rohlik** dá text, který vložíte do AI asistenta na Rohlik.cz.
- Bílkoviny a kalorie jsou **odhad**.
- **Tisk:** v plánovači ⋮ → **Vytisknout týden** otevře týden jako stránku A4 na výšku.
  Tlačítko „Vytisknout“ (nebo Ctrl+P). Nejlépe funguje z prohlížeče na počítači.
- **Vlastní recepty:** Kuchařka → **Přidat** → „Přidat recept, který znáte“: vložte odkaz na recept (většina
  receptových webů funguje nejlépe) nebo zkopírovaný text. AI ho převede a otevře v editoru ke kontrole.
  Doplněk stahuje jen veřejné weby, nikdy adresy z domácí sítě.
  Postup českých receptů zůstává doslova, přesná množství se nemění a u převedených
  (lžíce, hrnek…) uvidíte původní znění „Ve zdroji: …“.
- **Hodnocení:** ťukněte na jídlo v plánovači (nebo otevřete stránku receptu) dejte hvězdičky, ★ oblíbené nebo
  **Nechceme**. Oblíbené a dobře hodnocené recepty plánovač vybírá častěji, špatně hodnocené
  méně často a „Nechceme“ už nikdy. Vrátit je jde v Kuchařce (filtr „Nechceme“).
- **Automatické plánování** (Nastavení → Automaticky): ve zvolený den a hodinu (výchozí neděle 18:00)
  doplní příští týden a pošle upozornění do mobilu. Službu najdete ve Vývojářské nástroje → Akce
  (`notify.mobile_app_…`). Tlačítkem „Poslat zkušební upozornění“ si ji ověříte. Když doplněk v tu
  dobu neběží, naplánuje týden po spuštění, pokud od té doby neuplynulo víc než 12 hodin.

## Kontrola na skutečném Home Assistantu

Po instalaci nebo aktualizaci projděte:

1. **Doplněk běží:** v logu doplňku je `Jídelníček … starting` a žádné chyby. Watchdog nehlásí restarty.
2. **Panel:** Jídelníček v postranním panelu se otevře. Funguje přepínání záložek, navigace mezi týdny,
   otevření receptu i okno pro výběr receptu. Nikde se nezobrazí 404.
3. **Přístup jen přes panel:** port 8099 není zvenku dostupný (doplněk nemá namapované porty).
4. **Změny dat:** naplánování týdne, výměna jídla, uložení receptu i nastavení projdou bez chyby
   (ověří, že funguje kontrola požadavků přes HTMX).
5. **Senzory:** ve **Vývojářské nástroje → Stavy** je do minuty po spuštění všech 8 entit
   `sensor.meal_planner_*` se správnými atributy.
6. **Odkaz z karty:** odkaz „Otevřít jídelníček“ (`ingress_url`) otevře panel doplňku.
7. **Aktualizace po změně:** po výměně dnešního oběda se `sensor.meal_planner_today_lunch` změní do ~5 s.
8. **Časové pásmo:** po půlnoci (po 00:01) ukazují senzory nový den. Pásmo se bere z nastavení
   Home Assistantu.
9. **Restart Home Assistantu:** senzory se vrátí nejpozději do 10 minut.
10. **Kopírování v aplikaci:** v mobilní aplikaci Home Assistant (přes `http://`) tlačítko
    „Zkopírovat pro Rohlik“ buď zkopíruje text, nebo ukáže textové pole k ručnímu zkopírování.
11. **Fotka receptu** jde nahrát z mobilu (fotoaparát i galerie) a zobrazí se v kuchařce.
12. **Bez AI:** se smazaným API klíčem se plánuje jen z kuchařky a tlačítka AI nejsou vidět.
13. **Záloha:** částečná záloha doplňku obsahuje `/data/mealplanner.db` a složku `photos`.
14. **Bezpečnostní hlavičky:** v konzoli prohlížeče (F12) nejsou chyby „Content Security Policy“
    a panel se v Home Assistantu zobrazí (ne prázdný rámec).
15. **Zkušební upozornění:** Nastavení → Automaticky → „Poslat zkušební upozornění“ dorazí do mobilu
    a klepnutím se otevře Jídelníček.
16. **Automatické plánování:** po nastaveném čase je příští týden doplněný a přišlo upozornění
    (v logu doplňku `Auto-planning the week of …`).

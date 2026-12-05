# Changelog

## 0.9.0

- Tisk jídelníčku: v plánovači v nabídce ⋮ → „Vytisknout týden“. Celý týden na jednu stranu A4
  na výšku jako přehledný seznam: hlavní jídla tučně, opakované snídaně a svačiny „jako včera“,
  zbytky s tím, odkud jsou, bílkoviny na osobu a dole „Připravit předem“ se zaškrtávátky.

## 0.8.0

- Recept může sloužit víc jídlům: v editoru „Hodí se také jako“ (např. jogurt s cereáliemi jako
  snídaně i svačina). Plánovač ho nabídne i v těchto jídlech, Kuchařka ho najde pod všemi typy.
- Snídaně a svačiny se už nestřídají každý den: stejná vydrží několik dní po sobě (výchozí 3,
  Nastavení → Plánování) a nová začne o víkendu. Nákup je pak jednodušší.

## 0.7.0

- Kuchařka: jedno tlačítko „Přidat“ nabídne napsat vlastní recept, přidat recept z odkazu nebo textu,
  nebo ho nechat vytvořit AI. Nahoře je jen vyhledávání a typy jídel jako štítky, ostatní filtry
  jsou pod tlačítkem „Filtry“, takže recepty jsou hned vidět. Menší náhledy, bílkoviny na celé gramy.
- Nákup: dny jako kompaktní řada jako v plánovači, „Zkopírovat pro Rohlik“ je nahoře a položku
  „mám doma“ odškrtnete ťuknutím kamkoli na řádek.
- Recept: přehled bílkovin, kalorií, času a porcí na první pohled, číslované kroky postupu,
  oblíbené jako hvězdička u názvu. Méně používané akce (fotka, Nechceme, Smazat) jsou v nabídce „⋮“.
- Nastavení: lišta se sekcemi zůstává při posouvání nahoře.

## 0.6.0

- Přehlednější plánovač. Klepnutím na jídlo se otevře panel se vším, co s ním jde udělat (otevřít
  recept, vyměnit, navrhnout AI, zbytky, oblíbené, hodnocení, vyčistit) místo malé nabídky „⋮“.
- Kompaktnější karty jídel: štítky jsou na stejném řádku jako bílkoviny a čas.
- Horní lišta na jeden řádek; „Vyčistit týden“ je schované v nabídce „⋮“, ať se nedá omylem stisknout.
  „Dnes“ se ukáže jen u jiného týdne.
- Na mobilu jde mezi dny přejíždět prstem; dnešní den je v liště zvýrazněný.
- Na tabletu dva dny vedle sebe, na počítači celý týden.
- Spodní navigace už neprosvítá obsahem stránky.

## 0.5.1

- Věrnější import receptů: postup z českých receptů se přebírá doslova, zahraniční se překládá krok
  po kroku (žádné zkracování ani slučování). Přesná množství (g, kg, dkg, ml, dl, l, ks) se kopírují
  beze změny. U převedených množství (lžíce, hrnek, špetka, balení…) je u suroviny vidět původní
  znění „Ve zdroji: …“. Co se nepodaří zpracovat, skončí v poznámkách, nic se neztratí.

## 0.5.0

- Nový vzhled, který ladí s Home Assistantem: barvy, světlý/tmavý režim i zaoblení karet se berou
  z vašeho motivu v HA a mění se spolu s ním. V Nastavení → Vzhled jde pro dané zařízení zvolit
  i pevně světlý nebo tmavý režim.
- Na mobilu je navigace dole jako v aplikaci; nahoře už se neopakuje název „Jídelníček“.
- Čistší tlačítka, ikony z Home Assistantu, větší plochy pro prsty, jednotné štítky a karty.

## 0.4.0

- Import receptů: v Kuchařce → „Přidat recept, který znáte“ vložte odkaz na recept nebo jeho text.
  AI ho převede do češtiny a na gramy, odhadne bílkoviny a otevře ho v editoru jako koncept.
  Stahují se jen veřejné weby (max. 2 MB), nikdy adresy z vaší domácí sítě.

## 0.3.0

- Hodnocení z plánovače: hvězdičky, ★ oblíbené a „Nechceme“ přímo v menu ⋯ u jídla i na stránce
  receptu. Plánovač dává přednost oblíbeným, špatně hodnocené vybírá méně a „Nechceme“ už neplánuje.
- Automatické plánování: ve zvolený den a hodinu se doplní příští týden a přijde upozornění do mobilu
  (s tlačítkem pro zkušební upozornění).

## 0.2.1

- Zálohy: Home Assistant při záloze doplněk na pár sekund zastaví, aby se databáze zazálohovala
  v konzistentním stavu.
- Vývoj: automatické kontroly na GitHubu (testy, aktuální CSS, sestavení obrazu pro amd64 i aarch64).

## 0.2.0

- Lehké večeře: v Nastavení → Vaření a chutě zvolte „Lehká / studená“. K večeři se pak plánují
  sendviče, vajíčka na chlebu, wrapy a saláty (5 nových receptů), vaří se jen obědy a zbytky jdou na oběd.
- Bílkoviny se mezi jídla rozdělují samy podle stylu večeře; Nastavení ukazuje gramy na osobu
  místo procent (ruční procenta jsou pod „Pokročilé“).

## 0.1.1

- Oprava: senzory se do Home Assistantu neposílaly, protože doplněk nenašel přístupový token
  (nyní ho čte i z prostředí správce procesů s6). Bez tokenu se senzory vypnou a log to jasně řekne.

## 0.1.0 (unreleased)

- Kostra doplňku: ingress, záložky Plánovač, Kuchařka, Nákup, Nastavení.
- Databáze a 14 výchozích receptů, výpočet bílkovin na osobu, napojení na OpenAI a Mistral.
- Kuchařka: hledání a filtry, editor receptů, návrhy receptů od AI jako koncepty.
- Plánovač: týdenní mřížka (na mobilu po dnech), výměna receptů, zbytky z vaření do zásoby,
  automatické naplánování týdne, bílkoviny na osobu a den, limit čerstvého masa.
- Vařící dny: plánovač vaří větší várky ve dny, kdy je čas, a ostatní dny plánuje zbytky nebo rychlá jídla.
- Nastavení „Vaření a chutě“: vařící dny, styl jídel a suroviny, které nejíte (řídí se tím plánovač i AI).
- Nové výchozí recepty: známá domácí jídla (tortilly, club sandwich, kuře na paprice, chilli, čočka…).
- Fotky receptů z mobilu (zmenší se už v telefonu) a ikony podle hlavní bílkoviny.
- Snídaně s sebou: v pracovní dny plánovač dává jen snídaně, které jde vzít do práce.
- Nákup: nákupní seznam na vybrané dny, „Mám doma“, upozornění na nedávno objednané, export pro Rohlik, historie objednávek.
- Nastavení: osoby, pravidla plánování, oblíbené značky, suroviny, které nekupovat.
- Home Assistant: senzory s dnešními jídly, přípravou na zítřek a bílkovinami pro každou osobu
  (aktualizují se po změně, ve 00:01 a každých 10 minut; časové pásmo z Home Assistantu).
- Dokumentace: instalace, karta „Dnešní jídla“, automatizace na přípravu na zítřek, kontrolní seznam.

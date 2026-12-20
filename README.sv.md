# Vklass för Home Assistant

[English](README.md)

En inofficiell anpassad integration för [Vklass](https://www.vklass.se), den svenska skolplattformen.
Den läser information från ditt vårdnadshavarkonto och skapar sensorer per barn i Home Assistant.

## Vad den ger

Per barn: omsorgstider och en veckolista för omsorg, närvaro, nästa lektion, lunch, betyg, kursomdömen,
kommande frånvaro, idrottsdagar, kommande uppgifter (läxor och prov, med beskrivning och filer) och en kalender. För kontot: nyheter, olästa meddelanden och notiser.
Frånvaro kan anmälas för idag med en knapp, som är inaktiverad som standard.

<img src="Screenshot.png" alt="Ett barns enhet i Home Assistant med Vklass-sensorer" width="300">

## Installation

### HACS (anpassad databas)

1. Öppna menyn i HACS och välj **Anpassade databaser** (Custom repositories).
2. Lägg till databasens URL och välj kategorin **Integration**.
3. Installera **Vklass** och starta om Home Assistant.

### Manuellt

Kopiera `custom_components/vklass` till mappen `config/custom_components/` i Home Assistant och starta om.

## Inställning

Inställningarna nedan visas vid installationen och kan ändras senare under **Konfigurera**.

### Välj hur du loggar in

- **Sessionscookie (rekommenderas).** Fungerar med BankID och andra inloggningssätt. Logga in på Vklass i
  webbläsaren, kopiera värdet på cookien `se.vklass.authentication` och klistra in det vid installationen.
  Cookien kan gå ut. Då ber Home Assistant dig om en ny.
- **Användarnamn och lösenord.** Sparas i Home Assistants konfiguration. Använd det bara om du inte kan
  använda en cookie.

I båda fallen sparas hemligheten som vanlig text i Home Assistants konfigurationslagring.

1. Gå till **Inställningar → Enheter och tjänster → Lägg till integration** och sök efter **Vklass**.
2. Välj hur du loggar in och klistra sedan in cookien eller ange användarnamn och lösenord för ditt
   Vklass-konto. Inloggningen kontrolleras innan den sparas.

I samma dialogruta kan du välja vilka kalenderkategorier som visas i kalendern **Schema**. Du kan också dölja heldagshändelser som sträcker sig över flera dagar, till exempel hela terminer eller planeringar.

Barnen hittas på Vklass välkomstsida. Ett barn som nämns där men saknar kort får platshållarnamnet
`Student <id>` tills kortet kan läsas.

Organisationerna i rullistan på Vklass inloggningssida finns listade i [ORGANISATIONS.md](ORGANISATIONS.md).

## Uppdateringsschema

- **Full uppdatering:** kl. 07:00 och 17:00, samt när Home Assistant startar. Betyg och kurser hämtas bara på fredagar kl. 07 (och efter en omstart).
- **Närvaro och omsorgstider:** var 15:e minut på vardagar kl. 07:00–08:30 och kl. 15:30–17:00, så att du
  kan se om ett barn har kommit eller blivit hämtat. Hoppas över dagar då inget barn har omsorg.
- **Meddelanden och nyheter:** varje timme på vardagar, även nattetid vid cookie-inloggning (pausar 22–06 vid lösenordsinloggning). En gång per dag på helger, kl. 12. Den fulla uppdateringen hämtar dem också. Håller också sessionen vid liv. Den inaktiverade entiteten "Intervall meddelanden och nyheter" ändrar intervallet (15–240 minuter).
- **Nästa lektion** räknas om 10 minuter efter att varje lektion har börjat och strax efter att den har slutat.
- **Andra klockberoende värden**, som idag, lunchbytet kl. 15:00 och veckan som visas från lördag, räknas om
  en gång i timmen från sparad data. Vklass anropas inte för detta.
- **Uppdatera entitet:** `homeassistant.update_entity` på en valfri Vklass-entitet startar en full uppdatering direkt.

## Hålla sessionen vid liv

Kontrollen av meddelanden och nyheter varje timme håller också sessionen aktiv, så att en
sessionscookie inte förloras på grund av inaktivitet. En session har hållit i över 8 timmar utan något anrop. Om Vklass byter ut cookien sparas det nya värdet
automatiskt. Om sessionen ändå går ut ber Home Assistant dig att logga in igen.

## Entiteter som är inaktiverade som standard

När en entitet skapas första gången är den inaktiverad om den inte kan ha data för det barnet. Exempel är
närvaro och omsorgstider för ett barn utan omsorg. Aktivera dem i Home Assistant om du behöver dem. Reglerna gäller bara nya
entiteter, så befintliga entiteter behåller sitt tillstånd.

## Anmäla frånvaro

Varje barn har en knapp, **Anmäl frånvaro Vklass**. När du trycker på den anmäls frånvaro från aktuell
tid till 23:59 samma dag.

- Knappen är **inaktiverad som standard**. Aktivera den i entitetsinställningarna innan du använder den.
- Den gör ingenting om en frånvaro redan täcker aktuell tid.
- Efter anmälan kontrollerar integrationen att Vklass visar den nya frånvaron. Om den inte gör det
  visar Home Assistant ett felmeddelande, så att du kan kontrollera i Vklass själv.
- Kontrollera resultatet i Vklass första gången du använder den. Anmälningar går direkt till skolan.
- En anmälan från en tidpunkt efter skolans sista anmälningstid avvisas av Vklass, och knappen visar ett fel.

## Ändra omsorgstider (åtgärd)

Åtgärden `vklass.set_care_day` sparar omsorgstiderna för ett barn och en dag, på samma sätt som när du
ändrar omsorgsschemat i Vklass. Bara administratörer kan köra den från gränssnittet. Automationer och skript kan också köra den.

| Fält | Krävs | Beskrivning |
|---|---|---|
| `student_id` | ja | Barnets id i Vklass. Det är siffrorna i slutet av adressen till barnets sida i Vklass. |
| `school_id` | ja | Id för barnets skola eller förskola. |
| `date` | ja | Dagen som ska ändras. |
| `start`, `end` | ja | Omsorgstider, t.ex. `08:00` och `16:00`. |
| `on_leave` | nej | `true` markerar barnet som ledigt den dagen. |
| `message` | nej | Ett meddelande till personalen. Det skickas till skolan. |

```yaml
action: vklass.set_care_day
data:
  student_id: 111111
  school_id: 9001
  date: "2026-12-14"
  start: "08:00"
  end: "15:30"
```

Ändringen går direkt till skolan. Kontrollera i Vklass första gången du använder den.

## Uppgifter (läxor och prov)

Sensorn **Kommande uppgifter** räknar varje barns uppgifter de närmaste 14 dagarna. Attributet
`assignments` listar dem med den närmaste först, med `title`, `start`, `all_day`, `tags` (till exempel
`["Läxa", "Matematik"]`), `description` (ren text), `assessment` (bedömningstyp), `files`
(`name`, `url`, `extension`, `size`) och `url` (uppgiften i Vklass). Kalendern visar samma
beskrivning på uppgifter och kalenderhändelser.

Varje full uppdatering läser kalendern 14 dagar framåt och öppnar varje uppgifts sida för filer och
bedömningstyp (högst 20 sidor per uppdatering). Filernas innehåll laddas inte ner.

Med nedladdning av bilagor påslagen sparas filerna också i `media/vklass/uppgifter/`, och varje fil
får `local_url`, en signerad länk som öppnar den från en dashboard utan inloggning i Vklass (den som
har länken kan öppna filen tills den slutar gälla, efter 3 dagar). Varje uppgift får dessutom
`attachments` för `ai_task.generate_data`. Själva uppgiften sparas som `_uppgift.txt` bredvid filerna och länkas som `info_url`.

När en uppgift dyker upp som inte fanns tidigare skickas händelsen `vklass_new_assignment` med
barnets namn (`child`), `student_id` och samma fält som i attributet. Första uppdateringen efter en
start registrerar bara de uppgifter som finns, så en omstart meddelar dem inte igen.

## Föreslagna notiser

Fyra exempelautomationer finns i `examples/`, färdiga att kopiera in i Home Assistant:

- `notify_unread_messages.yaml`: olästa meddelanden eller notiser, öppnar Vklass när du trycker på notisen.
- `notify_new_news.yaml`: en ny nyhet, öppnar nyheten när du trycker på notisen.
- `notify_idrott_tomorrow.yaml`: kl. 19:00, påminner om vilka barn som har idrott i morgon.
- `notify_new_assignment.yaml`: en ny uppgift (läxa eller prov), öppnar den i Vklass när du trycker på notisen.

Byt notifieringstjänst i varje fil till din egen. De är exempel och ingen del av integrationen.
Se även `examples/automation_news_to_calendar.yaml` för AI-förslag på kalenderhändelser.

## Nya nyheter som händelse (veckobrev med bilagor)

Varje ny nyhet skickas en gång som händelsen `vklass_new_article`. Händelsen innehåller `id`, `title`,
`url`, `publish_date`, `author`, `children`, `tags`, `text` (inledning och brödtext), `text_truncated`, `backfill`, `files`,
`files_failed` och `attachments` (färdig att skicka som `attachments` till `ai_task.generate_data`).

Inställningar under Konfigurera:

| Inställning | Standard | Beskrivning |
|---|---|---|
| Hur långt bakåt nya nyheter skickas som händelse | 3 dagar | 3–60 dagar. Nyhetssensorn visar fortfarande de senaste 3 dagarna. |
| Högsta textlängd i händelsen | 2000 tecken | 0–20000. Händelser sparas i databasen, så håll den kort. Hela texten finns i `article.txt` när bilagor laddas ner. |
| Ladda ner bilagor till nyheter | Av | Sparar bilagorna med integrationens egen inloggning i `media/vklass/<datum>_<artikel-id>/` (med texten i `article.txt`). |
| Ta bort nedladdade bilagor efter | 30 dagar | 0–365. 0 behåller dem. |

**Integritet:** mediamappen syns för alla användare i Home Assistants mediabibliotek. Slå bara på
nedladdning om det är okej att skolans dokument syns där. Filer hämtas bara från `https://*.vklass.se`,
högst 25 MB, och en PDF som inte är hel sparas inte.

Nyheter som skickas första gången efter installationen, och nyheter äldre än 3 dagar när de upptäcks
(till exempel när tiden bakåt har ökats), har `backfill: true`, så att automationer kan hoppa över dem.

Åtgärder:
- `vklass.list_news` returnerar nyheterna från de senaste 1–60 dagarna med id, datum, titel, barn och
  bilagornas namn. Skickar ingen händelse.
- `vklass.resend_news_article` skickar den senaste nyheten, eller en med `article_id` upp till 60 dagar
  gammal, igen. För att testa automationer. Bara för administratörer (automationer och skript får
  anropa den).

`examples/automation_news_summary_ai.yaml` sammanfattar nya nyheter, bilagor inräknade, med en AI Task
och skickar sammanfattningen som notis.

## Ta bort integrationen

1. Gå till **Inställningar → Enheter och tjänster**, öppna **Vklass** och välj **Ta bort** i menyn.
2. Om du installerade med HACS tar du bort den där också. Annars raderar du `custom_components/vklass`.
3. Starta om Home Assistant.

Den sparade inloggningen tas bort med integrationen. Om du använde en sessionscookie kan du också
logga ut från Vklass i webbläsaren för att avsluta den sessionen.

## Integritet och säkerhet

- Ditt användarnamn och lösenord sparas som vanlig text i Home Assistants konfigurationslagring,
  som andra integrationer som loggar in med lösenord. Använd ett starkt lösenord och håll din
  Home Assistant-installation säker.
- Vissa Vklass-sidor innehåller länkar som ger åtkomst till en kalender utan inloggning. Dela inte
  dessa länkar och klistra inte in dem i ärenden, skärmdumpar eller chattar. Om en länk har delats,
  återkalla den i Vklass.
- Diagnostikfilen döljer inloggningsuppgifter och innehåller inga barnnamn eller id:n. Granska filen
  innan du bifogar den till ett ärende.

## Rapportera problem

Öppna ett ärende (issue) med:

1. Home Assistant-versionen och integrationens version (se manifestet).
2. Vad du förväntade dig och vad som hände.
3. De relevanta loggraderna (sök efter `vklass`), med namn och id:n borttagna.
4. Diagnostikfilen, nedladdad från integrationens sida.

## Ansvarsfriskrivning

Det här projektet är inte knutet till, godkänt av eller stött av Vklass. Använd det på egen risk.

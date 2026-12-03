# Enea G13active – zarządca energii (integracja Home Assistant) v1.0.1

Integracja steruje magazynem energii i odbiornikami pod trzystrefową taryfę
**G13active** Enei Operator, na podstawie prognozy produkcji PV.

## Instalacja

### Przez HACS (z GitHuba)

1. HACS → menu ⋮ → **Niestandardowe repozytoria**.
2. Wklej `https://github.com/Krzychurychu3/G13active`, typ **Integracja**, kliknij Dodaj.
3. Wyszukaj w HACS „Enea G13active”, kliknij **Pobierz**.
4. Zrestartuj Home Assistant.

### Ręcznie

1. Skopiuj folder `custom_components/enea_g13active` do `/config/custom_components/`.
2. Zrestartuj Home Assistant.

### Konfiguracja

1. Ustawienia → Urządzenia i usługi → Dodaj integrację → „Enea G13active”.
2. Wskaż encje:
   - **Prognoza PV na jutro** – wymagana (np. `sensor.energy_production_tomorrow` z Forecast.Solar).
   - **Prognoza PV na dziś** – zalecana; prognoza na całą dobę, nie „pozostało”.
   - **Poziom naładowania magazynu** – np. `sensor.inverter_battery`.
   - **Pojemność magazynu** w kWh.
   - **Sterowanie falownikiem** – Deye/Sunsynk przez Solarman albo „bez sterowania”.
   - **Przedrostek encji falownika** – dla `number.inverter_program_1_soc` wpisz `inverter`.
   - **Cena RCE** – opcjonalnie, potrzebna tylko do sprzedaży z magazynu.
   - **Odbiorniki** – opcjonalnie, przełączniki włączane w taniej strefie.
3. Po instalacji integracja działa w trybie podglądu. Sterowanie falownikiem
   włącza przełącznik **Sterowanie automatyczne**.

Przed włączeniem sterowania wyłącz inne automatyzacje, które zmieniają programy
Time of Use falownika (np. wcześniejszą automatyzację pod G12w).

## Strefy G13active (do 31.12.2026)

Takie same w dni robocze, weekendy i święta. Godziny według wyciągu z taryfy
Enei Operator, pkt 2.2.11.

| Miesiąc | Zalecane ograniczanie (najdrożej) | Zalecany pobór (najtaniej) |
|---|---|---|
| Styczeń | 7–10, 15–20 | 23–6 |
| Luty | 7–9, 16–21 | 23–6 |
| Marzec | 6–9, 16–23 | 10–16 |
| Kwiecień | 6–9, 18–23 | 10–16 |
| Maj–sierpień | 6–9, 18–23 | 9–17 |
| Wrzesień | 6–9, 17–23 | 10–16 |
| Październik | 7–9, 16–23 | 10–16 |
| Listopad | 7–9, 14–21 | 23–6 |
| Grudzień | 7–10, 13–20 | 23–6 |

Reszta doby to „pozostałe godziny”. Tabela jest w pliku `zones.py`
(`ZONE_TABLE`) – po zmianie taryfy wystarczy ją poprawić.

## Jak działa sterowanie magazynem

| Strefa | Co robi magazyn |
|---|---|
| Zalecany pobór | Dom bierze prąd z sieci, magazyn nie jest rozładowywany. Jeśli prognoza PV nie pokryje potrzeb do następnej taniej strefy, magazyn ładuje się z sieci do wyliczonego poziomu. |
| Pozostałe godziny | Magazyn zasila dom, ale zostawia rezerwę na nadchodzące drogie godziny. |
| Zalecane ograniczanie | Dom zasilany z magazynu do minimalnego SOC. |

Potrzebny poziom liczony jest godzina po godzinie: zużycie domu minus
prognozowana produkcja PV (rozłożona między wschodem a zachodem słońca),
od końca taniej strefy do początku następnej. Zimą tania strefa wypada w nocy
(ładowanie z sieci przy słabej prognozie), od marca do października – w środku
dnia, gdy pracuje PV.

### Falownik Deye / Sunsynk (Solarman)

Integracja wpisuje ten sam docelowy SOC i tryb ładowania do wszystkich sześciu
programów Time of Use, więc nie zmienia ich godzin. Zapis następuje tylko przy
zmianie wartości. Funkcja Time of Use musi być w falowniku włączona.

Po wyłączeniu przełącznika „Sterowanie automatyczne” integracja ustawia programy
na minimalny SOC bez ładowania z sieci (zwykła praca).

## Sprzedaż energii

W net-billingu energia oddana do sieci jest wyceniana po cenie rynkowej RCE,
niezależnie od stref G13active. Ceny są najniższe w słoneczne południe
(bywają ujemne – wtedy rozliczane jako 0), a najwyższe wieczorem.

- Nadwyżka z PV trafia do sieci dopiero po naładowaniu magazynu (tak jak dotąd).
- Przełącznik **Sprzedaż z magazynu** (domyślnie wyłączony): gdy cena RCE
  przekroczy ustawiony próg, falownik przechodzi w tryb „Selling First” i oddaje
  do sieci tylko tę energię, która nie będzie potrzebna do następnej taniej
  strefy. Po spadku ceny wraca poprzedni tryb pracy.
- W strefie zalecanego poboru magazyn nigdy nie sprzedaje.

Sprzedaż godzinowa ma sens tylko przy rozliczeniu po godzinowej cenie RCE.
Przy rozliczeniu po średniej miesięcznej (RCEm) pora oddania energii nie ma
znaczenia.

## Encje

- **Czujniki:** poziom naładowania magazynu, strefa (z planem dnia w atrybutach), tryb magazynu (z opisem
  decyzji i uwagami), docelowy SOC, energia potrzebna do taniej strefy,
  następna zmiana strefy, początek taniej strefy.
- **Czujniki binarne:** tani prąd, drogi prąd – do własnych automatyzacji.
- **Przełączniki:** sterowanie automatyczne, sprzedaż z magazynu, magazyn
  w pozostałych godzinach.
- **Liczby:** zużycie dobowe domu (domyślnie 15 kWh), korekta prognozy PV
  (80%), minimalny SOC (15%), minimalna cena sprzedaży RCE (0,80 zł/kWh).

## Stan sprawdzenia

Logika stref i planera oraz cała integracja przeszły 33 testy automatyczne
w Home Assistant 2026.2.3 z udawanym falownikiem. Integracja nie była
uruchamiana na prawdziwym falowniku Deye.

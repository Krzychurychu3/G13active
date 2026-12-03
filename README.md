# Enea G13active – zarządca energii (integracja Home Assistant) v1.2.0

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
   - **Licznik zużycia domu** – zalecany; narastający licznik energii, np.
     `sensor.inverter_total_load_consumption`. Z jego historii liczona jest prognoza zużycia.
   - **Sterowanie falownikiem** – Deye/Sunsynk przez Solarman albo „bez sterowania”.
   - **Przedrostek encji falownika** – dla `number.inverter_program_1_soc` wpisz `inverter`.
   - **Czujnik ceny RCE** – opcjonalnie, zapasowy; ceny integracja pobiera sama z PSE.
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

### Prognoza zużycia z historii

Jeśli wskażesz licznik zużycia domu, integracja raz na dobę czyta z rejestratora
Home Assistant jego godzinowe statystyki z ostatnich 400 dni i buduje prognozę:

- **profil godzinowy** z ostatnich 28 dni, osobno dla dni roboczych i weekendów;
- **poprawka sezonowa** z danych sprzed roku: o ile w tym samym tygodniu rok temu
  zużycie było wyższe lub niższe niż w czterech tygodniach przed nim (od 0,75 do 1,5);
- **zapas** ustawiany liczbą „Zapas prognozy zużycia” (domyślnie 10%).

Z tej prognozy liczone jest zużycie w drogich godzinach i poziom, do którego
trzeba naładować magazyn. Dopóki historii jest za mało (mniej niż kilka dni)
albo licznik nie jest wskazany, używane jest stałe „Zużycie dobowe domu”.
Bez danych sprzed roku poprawka sezonowa wynosi 1.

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
- Integracja sama pobiera z PSE ceny RCE na dziś i jutro (kwadranse; ceny na
  jutro pojawiają się wczesnym popołudniem).
- Przełącznik **Sprzedaż z magazynu** (domyślnie wyłączony): integracja liczy
  nadwyżkę, czyli energię, która nie będzie potrzebna do następnej taniej strefy,
  i wybiera najdroższe kwadranse przed tą strefą – tyle, ile trzeba, żeby przy
  ustawionej „Mocy sprzedaży z magazynu” oddać całą nadwyżkę. Tylko w nich
  falownik przechodzi w tryb „Selling First”; potem wraca poprzedni tryb pracy.
- Kwadranse z ceną poniżej „Minimalnej ceny sprzedaży RCE” są pomijane.
- W strefie zalecanego poboru magazyn nigdy nie sprzedaje.
- Integracja nie ładuje magazynu z sieci po to, żeby go potem sprzedać.

Sprzedaż godzinowa ma sens tylko przy rozliczeniu po godzinowej cenie RCE.
Przy rozliczeniu po średniej miesięcznej (RCEm) pora oddania energii nie ma
znaczenia.

## Encje

- **Czujniki:** poziom naładowania magazynu, prognoza zużycia w drogich godzinach,
  cena RCE (z planowanymi kwadransami sprzedaży w atrybutach), strefa (z planem dnia w atrybutach), tryb magazynu (z opisem
  decyzji i uwagami), docelowy SOC, energia potrzebna do taniej strefy,
  następna zmiana strefy, początek taniej strefy.
- **Czujniki stref:** następna strefa, prognoza zużycia do końca bieżącej strefy,
  prognoza zużycia w następnej strefie, prognoza PV w następnej strefie, zużycie
  w bieżącej strefie (dotąd) i zużycie w poprzedniej strefie. Dwa ostatnie liczone
  są z licznika zużycia domu i bez niego pozostają puste.
- **Czujniki binarne:** tani prąd, drogi prąd – do własnych automatyzacji.
- **Przełączniki:** sterowanie automatyczne, sprzedaż z magazynu, magazyn
  w pozostałych godzinach.
- **Liczby:** zużycie dobowe domu (domyślnie 15 kWh), korekta prognozy PV
  (80%), minimalny SOC (15%), minimalna cena sprzedaży RCE (0,80 zł/kWh),
  zapas prognozy zużycia (10%), moc sprzedaży z magazynu (5 kW).

## Stan sprawdzenia

Logika stref i planera oraz cała integracja przeszły 44 testy automatyczne
w Home Assistant 2026.2.3 z udawanym falownikiem. Integracja nie była
uruchamiana na prawdziwym falowniku Deye.

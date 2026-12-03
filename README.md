# Enea G13active – zarządca energii (integracja Home Assistant) v2.0.0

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

## Jak integracja decyduje

Co 5 minut integracja układa plan na najbliższe 36 godzin i dla każdej godziny
porównuje koszty:

- **cenę zakupu z sieci** w danej strefie G13active (trzy liczby do ustawienia
  z faktury: energia + dystrybucja, brutto),
- **cenę sprzedaży** – rynkową cenę RCE z PSE,
- **prognozę zużycia domu** z historii licznika,
- **prognozę produkcji PV** ze wskazanej encji,
- **sprawność magazynu** (domyślnie 90% na cały cykl) i ograniczenia mocy.

Z tych danych wybiera przebieg naładowania magazynu, przy którym rachunek jest
najniższy (koszt poboru z sieci minus przychód ze sprzedaży), i ustawia
falownik w jeden z czterech trybów:

| Tryb | Kiedy wygrywa |
|---|---|
| Ładowanie z sieci | Prąd jest teraz na tyle tani, że po stracie na sprawności nadal zastąpi droższy pobór później. Przy małej różnicy cen magazyn się nie ładuje. |
| Podtrzymanie (dom z sieci lub PV) | Energia w magazynie jest więcej warta w droższych godzinach albo PV pokrywa dom. |
| Zasilanie domu z magazynu | Prąd z sieci jest teraz droższy niż wartość energii w magazynie. |
| Sprzedaż z magazynu | Cena RCE jest wyższa niż koszt późniejszego odkupienia tej energii (albo jutro PV naładuje magazyn za darmo). |

Czujnik **Zalecane źródło energii** pokazuje wynik dla bieżącej godziny (sieć,
PV albo magazyn), a w atrybucie `plan_godzinowy` jest cały plan: strefa, zużycie,
PV, ceny, decyzja i poziom magazynu na koniec każdej godziny. Czujniki **Koszt
planu** i **Oszczędność dzięki magazynowi** podają wynik w złotych dla tego
horyzontu.

Założenie: nadwyżka PV ponad zużycie domu najpierw ładuje magazyn, a dopiero
reszta trafia do sieci (tak pracuje falownik w trybie „Load First”).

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

- Integracja sama pobiera z PSE ceny RCE na dziś i jutro (ceny na jutro pojawiają
  się wczesnym popołudniem). Dla godzin jeszcze nieopublikowanych przyjmuje cenę
  z tej samej godziny poprzedniego dnia.
- Przełącznik **Sprzedaż z magazynu** (domyślnie wyłączony) pozwala
  optymalizatorowi oddawać energię z magazynu. Sprzedaje tylko wtedy, gdy to
  obniża rachunek, w godzinach z najwyższą ceną.
- **Wartość sprzedanej energii (% RCE)** – ile złotówki z RCE faktycznie jest dla
  Ciebie warte (domyślnie 100%). Obniż, jeśli depozytu nie wykorzystujesz w całości.
- **Minimalna cena sprzedaży RCE** działa jak bezpiecznik: poniżej niej magazyn
  nie sprzedaje (domyślnie 0, czyli decyduje sam rachunek).
- Przy nadwyżce PV magazyn nie sprzedaje – wtedy do sieci idzie sama nadwyżka.

Sprzedaż godzinowa ma sens tylko przy rozliczeniu po godzinowej cenie RCE.
Przy rozliczeniu po średniej miesięcznej (RCEm) pora oddania energii nie ma
znaczenia.

## Encje

- **Czujniki decyzji:** zalecane źródło energii (z planem godzinowym), koszt planu,
  oszczędność dzięki magazynowi.
- **Czujniki:** poziom naładowania magazynu, prognoza zużycia w drogich godzinach,
  cena RCE (z planowanymi kwadransami sprzedaży w atrybutach), strefa (z planem dnia w atrybutach), tryb magazynu (z opisem
  decyzji i uwagami), docelowy SOC, energia potrzebna do taniej strefy,
  następna zmiana strefy, początek taniej strefy.
- **Czujniki stref:** następna strefa, prognoza zużycia do końca bieżącej strefy,
  prognoza zużycia w następnej strefie, prognoza PV w następnej strefie, zużycie
  w bieżącej strefie (dotąd) i zużycie w poprzedniej strefie. Dwa ostatnie liczone
  są z licznika zużycia domu i bez niego pozostają puste.
- **Czujniki binarne:** tani prąd, drogi prąd – do własnych automatyzacji.
- **Przełączniki:** sterowanie automatyczne, sprzedaż z magazynu.
- **Liczby – ceny:** cena zakupu w strefie zalecanego poboru (0,69 zł/kWh),
  w pozostałych godzinach (0,90) i w strefie zalecanego ograniczania (0,97);
  wartości domyślne są przykładowe – wpisz swoje z faktury.
- **Liczby – magazyn:** minimalny SOC (15%), sprawność (90%), moc ładowania
  z sieci (2 kW), moc sprzedaży (5 kW).
- **Liczby – prognozy:** zużycie dobowe domu (15 kWh, gdy brak historii), zapas
  prognozy zużycia (10%), korekta prognozy PV (80%).
- **Liczby – sprzedaż:** wartość sprzedanej energii (100% RCE), minimalna cena
  sprzedaży RCE (0 zł/kWh).

## Stan sprawdzenia

Logika stref i planera oraz cała integracja przeszły 43 testy automatyczne
w Home Assistant 2026.2.3 z udawanym falownikiem. Integracja nie była
uruchamiana na prawdziwym falowniku Deye.

# Sdílená textová schránka pro FreeBSD v UTM

Experimentální agent propojuje schránku macOS a X11 `CLIPBOARD` přes SPICE.
Cílová sestava je UTM/QEMU na Apple Silicon, FreeBSD 15.2 arm64, Xorg, i3
a xfce4-terminal. Ověření na skutečné dvojici Mac a VM ještě zbývá.
Podporuje prostý UTF-8 bez nulových bajtů do 1 MiB. Hostitel může limit
snížit. Obrázky, soubory a pouhé označení myší v X11 `PRIMARY` se nesdílejí.

## Spuštění na FreeBSD

V UTM zapni **Sharing → Clipboard Sharing**, přihlas se do i3 a ověř, že
ve VM existuje `/dev/vtcon/com.redhat.spice.0`. Z kořene klonu spusť jako
uživatel X11 následující příkaz. Pro tuto VM používáme `DISPLAY=:0`.

```sh
env DISPLAY=:0 sh guest-tools/setup.sh
```

Skript podle potřeby doinstaluje `python3` a `xclip` pomocí `pkg`, ověří
prostředí a spustí agenta na pozadí. Pro instalaci chybějících balíčků
si `su` vyžádá heslo roota ve VM. Potřebuješ Python 3.10+.

Pokud uživatel nemá práva ke čtení a zápisu na portu, `su` může vyžádat
heslo ještě jednou. Malý pomocný proces přes izolovaný systémový Python
otevře pojmenovaný port, nastaví skupiny a UID původního uživatele a teprve
poté spustí kód z klonu. Práva souborů v `/dev` zůstanou stejná.
Tento způsob předpokládá lokální X11 a standardní `~/.Xauthority`.

Příkaz `start` čeká na odpověď SPICE a hlásí `clipboard-by-demand=yes`,
`backend=x11` a PID. Skutečný přenos ověř v obou směrech podle další části.
Po ukončení SSH zůstane agent na pozadí. Po restartu VM spusť skript znovu.
Vždy sdílej schránku pouze mezi prostředími, kterým důvěřuješ. Kopírovaná
hesla a další citlivý text mohou být dostupné na obou stranách.

```sh
./guest-tools/utm-guest status
./guest-tools/utm-guest stop
```

Pro zkušební spuštění v popředí vyžaduje `run` přímý přístup k portu.
Předtím ukonči případnou běžící instanci. Kontroly `check.sh` a `doctor`
port neotevírají. `probe` vyzkouší komunikaci bez požadavku na obsah schránky.

```sh
./guest-tools/check.sh
./guest-tools/utm-guest doctor
./guest-tools/utm-guest probe --verbose
env DISPLAY=:0 ./guest-tools/utm-guest run --backend x11 --verbose
```

## Ověření obou směrů

- Na Macu zkopíruj v TextEditu text `Mac žluťoučký kůň` přes Cmd+C.
  V jiném okně xfce4-terminal vlož přes Ctrl+Shift+V. Při zkoušce
  v terminálu nemačkej Enter. Řádek zruš pomocí Ctrl+C.
- Ve FreeBSD vypiš `printf '%s\n' 'FreeBSD česká řeka'`, označ pouze
  výstup a použij Ctrl+Shift+C. V TextEditu vlož přes Cmd+V.
- Volitelný automatický test spusť z klonu stejné větve na Macu.
  **Přepíše obě schránky a původní obsah neobnoví.** Vyžaduje SSH do VM
  jako uživatel X11 na `:0`. Adresu VM dosaď za `IP_VM`. Test porovná
  délku a kontrolní součet krátkých textů s náhodným identifikátorem.
  Na výzvu přepni do okna VM. Při běžném používání agent SSH nepotřebuje.

  ```sh
  sh guest-tools/macos-check.sh mipam@IP_VM
  ```

## Diagnostika

- Příkaz `./guest-tools/utm-guest status` ve druhém terminálu ukáže
  stav agenta a posledního vlastníka. Lokální příkazy používají socket
  `~/.utm-guest/clipboard.sock` v soukromém adresáři s režimem 0700.
  Při hlášení obsazené adresy nejdřív zkontroluj běžící proces.
- `run --backend cli` umožní test bez X11. V jiném terminálu nabídni text
  pomocí `printf %s FreeBSD-test | ./guest-tools/utm-guest copy`. Text
  zkopírovaný na Macu lze ověřit přes `./guest-tools/utm-guest paste | hexdump -C`.
  Příkaz `clear` zahodí lokální kopii a uvolní vlastní nabídku.
- S XFIXES sleduje agent změny přes libxcb. Bez rozšíření pravidelně čte
  schránku pomocí xclip. V tomto režimu nemusí zachytit opakovanou kopii
  stejného textu. Pokud nelze otevřít X11, zkus agenta přímo z xfce4-terminal.
- Protokol spuštění na pozadí najdeš v `~/.utm-guest/agent.log`.
  Při chybě `SPICE port already open` zkontroluj přes `fstat` cíl odkazu
  `/dev/vtcon/com.redhat.spice.0`. Neotvírej současně druhého agenta.
- U velkých přenosů existuje [hlášení o ztrátě dat ve frontě
  virtio_console](https://reviews.freebsd.org/D60897). Agent na FreeBSD
  při nižší rychlosti portu dočasně nastaví 115200 pro větší frontu.
  Limit 1 MiB hlídá aplikace. Skutečná spolehlivá velikost závisí i na jádře.
- Po odpojení portu nebo při nedokončeném přenosu ukonči agenta a spusť
  ho znovu. Při hledání chyby začni krátkým textem. Uveď verzi FreeBSD,
  verzi UTM, stav `doctor`, výsledek `probe` a směr, ve kterém přenos selhal.

## Vývoj

Testy používají pseudoterminály, simulovaný protějšek SPICE a náhrady
nástrojů schránky. Nepotřebují přístup k portu UTM ani ke skutečné schránce.
Volitelný poslední krok sestaví samostatný soubor `utm-guest.pyz` pro Python.

```sh
cd guest-tools
python3 -m unittest discover -s tests -v
python3 build.py
```

Odkazy na [nastavení UTM](https://docs.getutm.app/settings-qemu/sharing/)
a [protokol SPICE](https://spice.pages.freedesktop.org/spice-space/agent-protocol.html).

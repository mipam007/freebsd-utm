# Sdílená textová schránka pro FreeBSD v UTM

Experimentální agent propojuje schránku macOS a X11 `CLIPBOARD` přes SPICE.
Cílová sestava je UTM/QEMU na Apple Silicon, FreeBSD 15.2 arm64, Xorg, i3
a xfce4-terminal. Ověření na skutečné dvojici Mac a VM ještě zbývá.
Podporuje prostý UTF-8 bez nulových bajtů do 1 MiB. Hostitel může limit
snížit. Obrázky, soubory a pouhé označení myší v X11 `PRIMARY` se nesdílejí.

## První spuštění

1. V UTM zapni **Sharing → Clipboard Sharing**. Ve FreeBSD musí běžet
   `virtio_console`. Příkazy níže spouštěj z kořene klonu pod uživatelem
   přihlášeným do i3. Kontrola funguje i bez Pythonu a neotevírá porty.

   ```sh
   ./guest-tools/check.sh
   ```

2. Potřebuješ Python 3.10+ a pro X11 také `xclip`. Chybějící balíčky může
   root doplnit příkazem `pkg install python3 xclip`. Agent nepotřebuje pip.
   V nové uživatelské relaci nebo po `rehash` v tcsh spusť diagnostiku.

   ```sh
   env DISPLAY=:0 ./guest-tools/utm-guest doctor
   ```

3. U `/dev/vtcon/com.redhat.spice.0` hledej `rw`. Do stejného portu
   smí v jednu chvíli zapisovat jediný agent. Pokud chybí oprávnění,
   zkontroluj jako root `ls -lL /dev/vtcon/com.redhat.spice.0` a
   `fstat /dev/ttyV0.2`, kde číslo nahraď skutečným cílem odkazu.
   Pro krátký test na vlastní VM si poznamenej původního vlastníka a režim.
   Jen u volného portu může root dočasně povolit přístup jednomu uživateli
   (zde `mipam`). Po testu obnov původní stav. Devfs může změny při
   restartu ztratit.

   ```sh
   chmod 600 /dev/vtcon/com.redhat.spice.0 && chown mipam /dev/vtcon/com.redhat.spice.0
   ```

4. Zpět jako běžný uživatel ověř komunikaci. Příkaz `probe` otevře port
   a vyjedná schopnosti bez požadavku na obsah schránky. Očekávej
   `clipboard-by-demand=yes`. Poté spusť agenta v popředí. V tmuxu bez
   nastaveného `DISPLAY` použij číslo běžícího X serveru, zde `:0`.

   ```sh
   ./guest-tools/utm-guest probe --verbose
   env DISPLAY=:0 ./guest-tools/utm-guest run --backend x11 --verbose
   ```

   Počkej na `clipboard-by-demand=yes` i v běžícím agentovi. Nově kopírovaný
   text může obsahovat citlivá data a bude dostupný na druhé straně. Pro
   ukončení stiskni Ctrl+C. Ladicí výpis ukazuje typy a velikosti zpráv,
   obsah schránky nevypisuje.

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
  Při běžném používání agent SSH nepotřebuje.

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

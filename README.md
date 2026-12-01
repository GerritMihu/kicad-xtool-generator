# kicad-xtool-generator

**KiCad-DXF → fertiges xTool-Studio-Projekt (`.xs`) für die Leiterplattenfertigung per Laser-Ablation.**

🇬🇧 [English summary below](#english)

Entwickelt an der HTL Steyr für den **xTool F2 Ultra**: Das Kupfer wird mit dem Faserlaser direkt abgetragen, ohne Ätzen. Das Skript ersetzt die Handarbeit in xTool Studio, also DXF importieren, Objekte zusammenführen und Parameter zuweisen. Übrig bleibt nur noch: **öffnen, ausrichten, starten.**

- eine einzige Datei, nur Python 3 (≥ 3.8, getestet 3.10 und 3.13), keine weiteren Pakete
- läuft unter Linux, Windows und macOS
- Parameter kommen aus einer Vorlage (`.xs`), die einmal in xTool Studio eingestellt wurde

Ausführliche Doku zum ganzen Ablauf (KiCad-Regeln, Export, Sicherheit, Nachbearbeitung): [PCB-Production-with-Laser](https://github.com/GerritMihu/PCB-Production-with-Laser)

## Installation

```bash
git clone https://github.com/GerritMihu/kicad-xtool-generator.git
```

oder als ZIP über [Releases](https://github.com/GerritMihu/kicad-xtool-generator/releases) herunterladen. `xs_from_dxf.py` und `vorlage_xtool_f2_ultra.xs` müssen im selben Ordner liegen.

Für viele Rechner per Ansible siehe [Verteilen per Ansible](#verteilen-per-ansible).

## Verwendung

**1. In KiCad exportieren** (Leiterplatteneditor → *Datei → Plotten*):

| Einstellung | Wert |
|---|---|
| Plotformat | DXF |
| Lagen | `F.Cu` (bzw. `B.Cu`) |
| *Auf allen Lagen plotten* | `Edge.Cuts` anhaken |
| Bohrlochmarkierungen | Kleine Bohrlochmarkierung |
| DXF-Optionen | Konturen ein, Millimeter |

Danach *Bohrdateien erzeugen …* → Excellon.

Oder ohne Oberfläche per `kicad-cli` (im Projektordner ausführen; `--use-contours` ist Pflicht, sonst fehlt die innere Randkontur):

```bash
kicad-cli pcb export dxf --layers F.Cu,Edge.Cuts --mode-single --use-contours --output-units mm --drill-shape-opt 1 -o laser/MEINPROJEKT-F_Cu.dxf MEINPROJEKT.kicad_pcb
kicad-cli pcb export drill --format excellon --excellon-separate-th --excellon-units mm -o laser/ MEINPROJEKT.kicad_pcb
```

**2. Projekt erzeugen:**

```bash
python3 xs_from_dxf.py MEINPROJEKT-F_Cu.dxf --drill MEINPROJEKT-PTH.drl --preview
```

(Windows: `py` statt `python3`. Nach der Installation per Ansible: `xtool-generator …`)

**3. Kontrollieren:** `MEINPROJEKT-F_Cu_vorschau.svg` im Browser öffnen. Grau = wird graviert, rot = Konturschnitt, blau = Bohrungen.

**4. Lasern:** In xTool Studio `MEINPROJEKT-F_Cu.xs` **öffnen**, Platine ausrichten, Absaugung einschalten. Dann zuerst die Leinwand **„1 Bohrungen“** starten und danach die Leinwand **„2 Gravur + Kontur“**. Die Platine dazwischen nicht bewegen.

### Optionen

| Option | Zweck |
|---|---|
| `--drill DATEI …` | Bohrdateien (PTH, NPTH). Bohrungen werden mit den Parametern des Konturschnitts **zuerst** ausgeschnitten |
| `--eine-leinwand` | Bohrungen nicht auf eine eigene Leinwand legen, sondern als erste Ebene (xTool hielt diese Reihenfolge im Test nicht ein) |
| `--mirror` | Unterseite (B.Cu) spiegeln |
| `--preview [DATEI]` | SVG-Kontrollbild schreiben |
| `-o DATEI.xs` | Ausgabename (Standard: wie die DXF) |
| `-t VORLAGE.xs` | eigene Vorlage statt `vorlage_xtool_f2_ultra.xs` |

### Ergebnis in xTool Studio

- Leinwand **„1 Bohrungen“**: Schnitt mit den Parametern des Konturschnitts. Wird zuerst gestartet, damit die Wärme beim Bohren noch nicht durch die Gravur aufgestaut ist.
- Leinwand **„2 Gravur + Kontur“**:
  1. **Kupfer**: Gravieren (Füllung), gelasert wird nur zwischen den Leiterbahnen
  2. **Platinenumriss**: Schnitt

Die Bohrungen liegen auf einer eigenen Leinwand, weil xTool Studio die Ebenenreihenfolge innerhalb einer Leinwand im Test nicht eingehalten hat.

## Eigene Parameter / andere Schule

Die mitgelieferte Vorlage enthält die Parameter der HTL Steyr (FR4, Faser-IR):

| | Leistung | Geschwindigkeit | Durchgänge | Sonstiges |
|---|---|---|---|---|
| Gravieren | 80 % | 2400 mm/s | 10 | 240 Linien/cm, 45°, Konturverfolgung |
| Schnitt (Kontur + Bohrungen) | 100 % | 125 mm/s | 3 | 30 ns, 60 kHz, Wobble, 2 Tabs |

Für andere Platten oder Maschinen eine **eigene Vorlage** anlegen:
1. In xTool Studio eine Platine von Hand vorbereiten, mit genau **einem** Füllobjekt (Gravieren) und **einem** Schnittobjekt (Kontur).
2. Die Parameter einstellen und das Projekt als `.xs` speichern.
3. Das Projekt mit `-t meine_vorlage.xs` verwenden oder als `vorlage_xtool_f2_ultra.xs` neben das Skript legen.

> Die Vorlage verweist auf das Material „CU FR4 V6“ aus dem xTool-Konto der HTL Steyr. In anderen Konten fehlt dieses Material. Die Parameter sind trotzdem im Projekt gespeichert, bitte nach dem Öffnen kontrollieren.

## Verteilen per Ansible

```yaml
- name: kicad-xtool-generator holen
  ansible.builtin.git:
    repo: https://github.com/GerritMihu/kicad-xtool-generator.git
    dest: /opt/kicad-xtool-generator
    version: v1.0.0

- name: Befehl xtool-generator für alle Benutzer
  ansible.builtin.file:
    src: /opt/kicad-xtool-generator/xs_from_dxf.py
    dest: /usr/local/bin/xtool-generator
    state: link
```

## Automatisch in GitHub Actions (KiBot)

```yaml
- name: xTool-Projekt erzeugen
  run: |
    git clone --depth 1 --branch v1.0.0 https://github.com/GerritMihu/kicad-xtool-generator.git /tmp/xg
    python3 /tmp/xg/xs_from_dxf.py laser/dxf/*-F_Cu.dxf -o laser/xtool.xs --drill laser/gerber/*.drl --preview
```

Passende KiBot-Config: [laser.kibot.yaml](https://github.com/GerritMihu/PCB-Production-with-Laser/blob/main/kibot/laser.kibot.yaml)

## Wie es funktioniert

- `.xs` ist ein ZIP mit JSON-Dateien. Die Vektordaten werden per SHA256 referenziert.
- KiCad schreibt im DXF lose `LINE`/`ARC`/`CIRCLE`-Elemente. Das Skript verkettet sie zu geschlossenen Konturen, so wie xTool Studio beim Import.
- Die innere Kontur des Platinenrands wird aus der Füllung genommen und als Schnittlinie verwendet. Durch die Gerade/Ungerade-Füllung wird genau das Kupfer zwischen den Leiterbahnen abgetragen.
- Getestet gegen ein von Hand erstelltes Projekt: Die Füllung ist pixelgenau identisch.

## Stand

- ✅ xTool Studio 1.11.9 öffnet die erzeugten Dateien (Windows und Linux/Wine)
- ⏳ Reihenfolge Bohrungen → Gravur → Kontur an der Maschine noch zu bestätigen
- Nicht von xTool unterstützt oder geprüft, Nutzung auf eigene Verantwortung. Laser nur mit Aufsicht betreiben.

## Entwicklung

```bash
python3 -m unittest discover -s tests -v
```

---

## English

Turns a KiCad copper DXF (with `Edge.Cuts` plotted on all layers) and optional Excellon drill files into a ready-to-run **xTool Studio project** for direct copper ablation on the xTool F2 Ultra. You get: holes cut first, copper engraved only between the tracks, board outline cut. Laser parameters come from a template `.xs` you set up once in xTool Studio.

```bash
python3 xs_from_dxf.py board-F_Cu.dxf --drill board-PTH.drl --preview   # --mirror for B.Cu
```

Single file, Python 3 standard library only. MIT licensed. Not affiliated with xTool.

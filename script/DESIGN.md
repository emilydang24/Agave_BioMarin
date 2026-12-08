# POM2 worklist builder: design

2026-11-16 · laptop-assaydev · approved by Leo; updated after the independent review

**Question it answers** (Leo): "extract all input.csv info and generate a venus_input.csv that builds the pipetting
sequence", leaving "the logical sorting/sequencing step to the python script".

## What it does

`pom2_worklist.exe <input.csv> <destination barcode>`. VENUS scans the reaction plate, then runs the exe with
`SyncShell`, which waits for it and returns its exit code. The exe writes `venus_input.csv`, which VENUS executes
row by row.

1. **Clear** the last run's outputs first, so a refused run never leaves an old worklist or an old `OK`.
2. **Read** `input.csv` (Benchling export, UTF-8) and check each row: 7 columns present (extra ones ignored), no empty
   cells, plain numbers only (no `nan`, exponents or underscores), well names like `B3`, `DestinationID` on the
   reaction plate.
3. **Group** rows into chains, one per sample prep, keyed by `SampleBarcode` + `DestinationID`; order each chain by DF.
   A sample with 3 preps is 3 chains, so triplicates and mixed plates need no change.
4. **Validate**, refusing the whole file on any failure: one `SourceID` and `SampleType` per chain; volumes multiply
   out to each DF; transfer, diluent and well volumes within limits; dead volume left in every well; each reaction
   well used once; each tube holds one sample and isn't drawn past its limit.
5. **Assign intermediate wells**, packed with no gaps to save plastic: steps in run order (lowest DF first, then input
   order) fill each plate column A–H, then the next column, then the next plate (`Plate2`), up to the configured number
   of plates. A plate fills only after 96 real dilutions; a step's source was always placed earlier.
6. **Build rows** in the agreed 12 columns:
   `SampleBarcode, DestinationBarcode, SampleType, DilutionFactor, Source, SourceID, Intermediate, IntermediateID,
   DestinationID, TransferVolume, DiluentVolume, TransferToFinal`. Numbers are written plainly (`40`, not `40.0`).
7. **Sort** by DF → intermediate plate → column → row: each run of up to 8 rows is one 8-channel pass, and every
   source well exists before it is used (a step always draws from a lower DF).
8. **Write** each worklist to a temporary file and rename it. Also write `venus_input_by_sample.csv` for scientists.
9. **Report:** exit code 0 and `venus_status.txt` holding `OK`, or exit code 1 and `ERROR: <reason>` with no worklist.
   The status file is a one-column table with the header `Status`, because VENUS's File Open maps columns by header
   name (Programmer's Manual PDF p. 319).

**Form:** one Python file, standard library only. Every function has a one-to-two-sentence comment for the scientists.
Compiled with PyInstaller. **Output files** have fixed names beside `input.csv`, so VENUS can always find them and the
exe can always clear them. **Settings** in `config.toml` beside the exe (house rule 15), each range-checked: plate
names and size, maximum intermediate plates, reaction plate size, volume limits, dead volume, per-tube limit,
reaction transfer volume, DF tolerance. **Tests:** 16, covering the demo, plate overflow, run order and every refusal.

## Guards

- **May:** read `input.csv` and `config.toml`; write the two worklists and `venus_status.txt`.
- **Must never:** send anything to the instrument, change `input.csv`, guess a missing or inconsistent value, or
  leave a partial, invalid or outdated `venus_input.csv`.
- **Source of truth:** `input.csv`. The script checks that it is consistent and physically possible, not the assay
  choices Benchling makes (sample type names, plate layout, reference wells).
- **Risk:** the output drives a liquid handler with limited samples. The first live run happens only after a VENUS
  simulation of the output and Leo's yes. Scientists review the script; Leo approves changes to the columns.

## First demo

Today's `input.csv`: 8 samples (M15925 … M16352), 2 preps each, 16 chains. Output is byte-identical to the reviewed
`mock_venus_input_by_df.csv` and `mock_venus_input_by_sample.csv`. Altered copies are refused with the line named.

## Decided (Leo, 2026-11-16)

- Plate-type agnostic: intermediate plates are `Plate1`, `Plate2`, … The STAR has 10+ free nests.
- VENUS uses a per-channel liquid class array; the 8 channels can aspirate a column of sample tubes at once.
- One destination plate per run. Two plates would need a plate column in `input.csv`; later.
- Intermediate plates are thrown away, so wells are packed densely (2026-11-19; replaced one block width per run,
  which left whole columns empty). Example: 38 samples with one at 1:50000 now need 2 intermediate plates, not 5.
  A sample's chain is no longer in one row; venus_input_by_sample.csv and the plate-map PNG show it.
- `input.csv` is the source of truth for sample types, reference wells and layout.
- Mixing and the diluent-then-transfer order stay fixed in VENUS (no extra columns).
- No `Pass` column and no intermediate row remap: VENUS takes up to 8 rows of the same DF per step. D129 and H301
  have exactly 8 channels, which have random access and may serve a sequence in any order (Programmer's Manual
  §14.7, PDF p. 213); out-of-order or multi-column groups only cost extra moves. A 16-channel STAR would need this
  revisited.

## Confirmed in VENUS 6.3.2 simulation (gp-laptop, 2026-11-16)

A mock HSL method ran `pom2_worklist.py` through `.venv` Python (not yet the compiled exe); traces
`pom2_mock_2ef2136e…_Trace.trc` and `status_noheader_4279c718…_Trace.trc` in `C:\Program Files (x86)\Hamilton\LogFiles`.
1. **Arguments:** `Util::SyncShell(command, 1, exitCode)` passed a quoted path with a space and the barcode
   `00012 345` intact. The window-style argument must be 1–4 (0 is rejected).
2. **Exit code:** 0 on the good run, 1 on an empty barcode.
3. **Status file:** read through its `Status` header (`OK`, and the refusal reason). A file without the header
   opens but gives no record, so the header is required.
4. **Worklist:** all 36 rows read, fields as `hslString` or `hslFloat`; leading zeros kept; `TRUE`/`FALSE` as text.

VENUS's call: check the exit code first, then that `Status` equals `OK`; treat a missing status file as a refusal.

## Open questions

1. Per-channel liquid class array: documented (§14.4, PDF p. 203, "Use Multiple Array Values") but not yet run;
   confirm when the real method is built in the Method Editor, then do a water run on the STAR with today's input.
2. The 25 µL reaction transfer is set in both VENUS and `config.toml` (used only to check final wells hold enough);
   they must be changed together.

## Sources

Requirements PDF; workbook v2; `input.csv`; worklist drafts v2 and v3. SOP EXP24001840 (hitpicking), pp. 2, 4–5, 9,
12. VENUS 6.3 Programmer's Manual, PDF p. 258 (`SyncShell`), pp. 406 and 410 (mixing), p. 213 (§14.7 random access),
p. 203 (§14.4 array values); §14.12.22 via the
`hamilton-venus` skill's library notes (`Util::SyncShell(cmd, 1, exitCode)` returns the exit code). STAR master module
spec E289002a rev 2.7, p. 33. Liquid Handling Reference Guide rev 2, p. 22. HSL predefined constants
(hsl-documentation.readthedocs.io): `hslSynchronous`.

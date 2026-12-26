# Garage Twin: Smart Parking Admin (Streamlit)

Camera reads the number plate, the app assigns a slot and issues a token with a QR code.
At exit the QR is scanned, the fee is shown, and the slot is released after payment.
An admin can explore the whole garage in 3D and see which slots are taken.

## Run

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
streamlit run app.py
```
Open http://localhost:8501. Click **Load demo vehicles** in the sidebar for sample data.
The first plate read downloads the pretrained models (about 100 MB), so it is slower once.
The 3D view loads its graphics library and fonts from the internet.

## How a plate is read (ready-made pretrained models, no training)

1. **Plate detector:** YOLOv9 plate model (`fast-alpr` / `open-image-models`, small ONNX file).
2. **Text reader:** EasyOCR on the cropped plate.
3. **Clean-up (`anpr.py`):** removes the "IND" strip text and fixes look-alike characters (O/0, I/1, B/8)
   using the Indian layout `SS DD LL NNNN`.
4. **Video:** every 5th frame is read and the plate seen most often wins.
5. The operator always sees the reading in an editable box before the token is issued.

If the detector is missing, EasyOCR reads the whole photo. If both are missing, type the plate.

## Tabs

* **3D garage**: orbit or walk, isolate floors, search plates, click a car for its token and QR.
* **Entry gate**: camera, photo, video or typed plate, then slot assignment and token with QR.
* **Exit gate**: scan the QR (camera or image) or enter token/plate, collect the fee, release the slot.
* **Records**: all tickets, revenue today, CSV export.

## Files

| File | Purpose |
|---|---|
| `app.py` | Streamlit screens |
| `core.py` | Layout (251 slots), SQLite database, slot assignment, tokens, tariff, QR create/decode |
| `anpr.py` | Plate detection, reading and clean-up |
| `garage_3d.html` | The 3D garage (three.js); the app injects live data |

Tariff is `TARIFF` in `core.py`; slot rules are `SLOT_FOR` in `core.py`. Data is stored in `parking.db` (SQLite).

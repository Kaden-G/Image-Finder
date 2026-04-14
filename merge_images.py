import os
import re
import pandas as pd
from pathlib import Path
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.utils import get_column_letter
from openpyxl.drawing.image import Image as XLImage
from openpyxl.styles import Font as XLFont
from PIL import Image as PILImage
import io


def sanitize(text: str, max_len: int = 40) -> str:
    text = text.lower().strip()
    text = re.sub(r'[^a-z0-9]+', '-', text)
    text = text.strip('-')
    return text[:max_len]


def clean_manufacturer(text: str) -> str:
    text = re.sub(r'\s*-\s*[A-Z0-9]+$', '', text.strip())
    return text


def make_filename(row_index: int, manufacturer: str, description: str,
                  total_rows: int = 10000) -> str:
    m = sanitize(manufacturer)
    d = sanitize(description)
    width = max(4, len(str(total_rows - 1)))
    return f"{row_index:0{width}d}_{m}_{d}.jpg"


def build_lookup(images_dir: Path) -> dict:
    lookup = {}
    for f in images_dir.glob("*.jpg"):
        lookup[f.name] = str(f)
    return lookup


def make_thumbnail(image_path: str, size: tuple = (80, 80)) -> io.BytesIO:
    """Resize image to thumbnail and return as BytesIO for embedding."""
    img = PILImage.open(image_path)
    img.thumbnail(size, PILImage.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format='JPEG')
    buf.seek(0)
    return buf


def main():
    csv_path = Path(r"c:/Users/N7246G/OneDrive - Lockheed Martin US/Desktop/asset-image-finder3.0/Image-Finder/Sunnyvale Assets.csv")
    images_dir = Path(r"C:\Users\N7246G\OneDrive - Lockheed Martin US\Desktop\asset-image-finder3.0\Image-Finder\output\job_1f92601b\images")
    output_path = Path(r"c:/Users/N7246G/OneDrive - Lockheed Martin US/Desktop/asset-image-finder3.0/Image-Finder") / "Sunnyvale_Assets_with_images_v3.xlsx"

    if not images_dir.exists():
        print(f"ERROR: Images folder not found: {images_dir}")
        return

    # Load CSV
    df = pd.read_csv(csv_path, encoding='latin-1')
    total_rows = len(df)
    print(f"Loaded {total_rows} rows from CSV")

    # Deduplicate but preserve original row index for filename matching
    df_unique = df.drop_duplicates(subset=['Manufacturer', 'Short Description'])
    print(f"Unique assets: {len(df_unique)}")

    # Build image lookup
    image_lookup = build_lookup(images_dir)
    print(f"Images found in folder: {len(image_lookup)}")

    # Match images to rows using original CSV index
    matched = 0
    image_filenames = []
    image_statuses = []
    image_paths = []

    for idx, row in df_unique.iterrows():
        mfr_clean = clean_manufacturer(row['Manufacturer'])
        filename = make_filename(idx, mfr_clean, row['Short Description'], total_rows)
        if filename in image_lookup:
            full_path = image_lookup[filename]
            image_filenames.append(filename)
            image_statuses.append('Found')
            image_paths.append(full_path)
            matched += 1
        else:
            image_filenames.append('')
            image_statuses.append('Not Found')
            image_paths.append('')

    df_unique = df_unique.copy()
    df_unique['Image Filename'] = image_filenames
    df_unique['Image Status'] = image_statuses
    df_unique['Image Path'] = image_paths
    print(f"Matched {matched} of {len(df_unique)} unique assets to images")

    # Write to xlsx
    wb = Workbook()
    ws = wb.active
    ws.title = "Assets"

    THUMB_SIZE = (80, 80)
    ROW_HEIGHT = 65  # pixels → Excel row height units (approx)

    header_fill = PatternFill("solid", start_color="1F3864", end_color="1F3864")
    header_font = Font(name="Arial", bold=True, color="FFFFFF", size=10)
    header_align = Alignment(horizontal="center", vertical="center", wrap_text=True)
    data_font = Font(name="Arial", size=10)
    found_fill = PatternFill("solid", start_color="E2EFDA", end_color="E2EFDA")
    not_found_fill = PatternFill("solid", start_color="FCE4D6", end_color="FCE4D6")
    link_font = Font(name="Arial", size=10, color="0563C1", underline="single")

    # Build headers — add Thumbnail col at the end
    data_cols = [c for c in df_unique.columns if c != 'Image Path']
    headers = data_cols + ['Thumbnail']

    for col_idx, header in enumerate(headers, 1):
        cell = ws.cell(row=1, column=col_idx, value=header)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = header_align

    ws.row_dimensions[1].height = 20

    thumb_col_idx = len(headers)  # last column = Thumbnail
    status_col_idx = headers.index('Image Status') + 1
    filename_col_idx = headers.index('Image Filename') + 1

    print("Embedding thumbnails...")
    for excel_row, (_, row) in enumerate(df_unique.iterrows(), start=2):
        is_found = row['Image Status'] == 'Found'
        ws.row_dimensions[excel_row].height = ROW_HEIGHT

        # Write all data columns except Image Path
        for col_idx, col_name in enumerate(data_cols, 1):
            value = row[col_name]
            cell = ws.cell(row=excel_row, column=col_idx, value=value)
            cell.font = data_font
            cell.alignment = Alignment(vertical="center", wrap_text=False)

            if col_name == 'Image Status':
                cell.fill = found_fill if is_found else not_found_fill

            # Make Image Filename a hyperlink if found
            if col_name == 'Image Filename' and is_found and row['Image Path']:
                cell.hyperlink = row['Image Path']
                cell.font = link_font

        # Embed thumbnail in last column
        if is_found and row['Image Path']:
            try:
                buf = make_thumbnail(row['Image Path'], THUMB_SIZE)
                img = XLImage(buf)
                img.width = THUMB_SIZE[0]
                img.height = THUMB_SIZE[1]
                cell_addr = f"{get_column_letter(thumb_col_idx)}{excel_row}"
                ws.add_image(img, cell_addr)
            except Exception as e:
                ws.cell(row=excel_row, column=thumb_col_idx, value=f"Error: {e}")

    ws.freeze_panes = "A2"

    # Set thumbnail column width
    ws.column_dimensions[get_column_letter(thumb_col_idx)].width = 14

    # Auto-fit other column widths
    for col_idx in range(1, thumb_col_idx):
        col_cells = list(ws.columns)[col_idx - 1]
        max_len = max((len(str(c.value)) if c.value else 0) for c in col_cells)
        ws.column_dimensions[get_column_letter(col_idx)].width = min(max_len + 2, 40)

    # Summary sheet
    ws2 = wb.create_sheet("Summary")
    ws2["A1"] = "Summary"
    ws2["A1"].font = Font(name="Arial", bold=True, size=14)
    ws2["A3"] = "Total Unique Assets"
    ws2["B3"] = len(df_unique)
    ws2["A4"] = "Images Found"
    ws2["B4"] = matched
    ws2["A5"] = "Images Not Found"
    ws2["B5"] = len(df_unique) - matched
    ws2["A6"] = "Match Rate"
    ws2["B6"] = "=B4/B3"
    ws2["B6"].number_format = "0.0%"
    for row in ws2.iter_rows(min_row=3, max_row=6):
        for cell in row:
            cell.font = Font(name="Arial", size=11)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(output_path)
    print(f"\nDone! Saved to: {output_path}")
    print(f"Match rate: {matched}/{len(df_unique)} ({matched/len(df_unique)*100:.1f}%)")


if __name__ == "__main__":
    main()
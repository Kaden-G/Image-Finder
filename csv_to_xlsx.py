#!/usr/bin/env python3
"""
csv_to_xlsx.py
Converts results.csv + output/images/ into an Excel file
with images embedded in the last column of each row.

Usage:
    python csv_to_xlsx.py
    python csv_to_xlsx.py --csv output/results.csv --images output/images --out output/assets_with_images.xlsx
"""

import argparse
import csv
from pathlib import Path
from openpyxl import Workbook
from openpyxl.drawing.image import Image as XLImage
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter

ROW_HEIGHT_PX = 120
IMG_MAX_W = 160
IMG_MAX_H = 110


def fit_image(img_path: Path, max_w: int, max_h: int) -> tuple[int, int]:
    """Return scaled (width, height) preserving aspect ratio."""
    from PIL import Image
    with Image.open(img_path) as im:
        w, h = im.size
    ratio = min(max_w / w, max_h / h)
    return int(w * ratio), int(h * ratio)


def build_xlsx(csv_path: Path, images_dir: Path, output_path: Path) -> tuple[int, int]:
    """Render `csv_path` + `images_dir` into a styled .xlsx at `output_path`.

    Returns (total_rows, found_count). Raises FileNotFoundError if inputs are
    missing and ValueError if the CSV has no data rows. Callers (CLI + web UI)
    wrap this in their own error handling.
    """
    csv_path    = Path(csv_path)
    images_dir  = Path(images_dir)
    output_path = Path(output_path)

    if not csv_path.exists():
        raise FileNotFoundError(f"CSV not found: {csv_path}")
    if not images_dir.exists():
        raise FileNotFoundError(f"Images folder not found: {images_dir}")

    # Read CSV
    with open(csv_path, newline='', encoding='utf-8') as f:
        reader = csv.DictReader(f)
        rows = list(reader)
        fieldnames = reader.fieldnames or []

    if not rows:
        raise ValueError("CSV is empty")

    wb = Workbook()
    ws = wb.active
    ws.title = "Asset Inventory"

    # Styles
    header_font    = Font(name='Arial', bold=True, color='FFFFFF', size=10)
    header_fill    = PatternFill('solid', start_color='1F3864')
    header_align   = Alignment(horizontal='center', vertical='center', wrap_text=True)
    cell_font      = Font(name='Arial', size=9)
    cell_align     = Alignment(horizontal='left', vertical='center', wrap_text=True)
    center_align   = Alignment(horizontal='center', vertical='center')
    thin_border    = Border(
        left=Side(style='thin', color='D3D3D3'),
        right=Side(style='thin', color='D3D3D3'),
        top=Side(style='thin', color='D3D3D3'),
        bottom=Side(style='thin', color='D3D3D3'),
    )
    alt_fill = PatternFill('solid', start_color='F2F5FB')

    # Build column list — all CSV columns + Image column at end
    # Drop 'image_filename' from display (redundant once image is embedded)
    display_cols = [c for c in fieldnames if c != 'image_filename']
    all_cols = display_cols + ['Image']

    # Write header row
    for col_idx, col_name in enumerate(all_cols, start=1):
        cell = ws.cell(row=1, column=col_idx, value=col_name.replace('_', ' ').title())
        cell.font   = header_font
        cell.fill   = header_fill
        cell.alignment = header_align
        cell.border = thin_border

    ws.row_dimensions[1].height = 30

    # Column widths
    col_widths = {
        'contract number': 16,
        'contract name': 16,
        'cat': 6,
        'fsc': 6,
        'property coordinator name': 22,
        'inventory date': 14,
        'equip item number': 18,
        'short description': 36,
        'model number': 16,
        'manufacturer serial number': 22,
        'manufacturer part number': 22,
        'manufacturer': 20,
        'image_url': 12,
        'search_query': 20,
        'status': 10,
        'image': 22,
    }
    for col_idx, col_name in enumerate(all_cols, start=1):
        width = col_widths.get(col_name.lower(), 16)
        ws.column_dimensions[get_column_letter(col_idx)].width = width

    image_col_idx = len(all_cols)  # last column

    # Write data rows
    for row_idx, row in enumerate(rows, start=2):
        # Alternating row fill
        fill = alt_fill if row_idx % 2 == 0 else None

        for col_idx, col_name in enumerate(display_cols, start=1):
            cell = ws.cell(row=row_idx, column=col_idx, value=row.get(col_name, ''))
            cell.font      = cell_font
            cell.alignment = cell_align
            cell.border    = thin_border
            if fill:
                cell.fill = fill

        # Image cell border + fill
        img_cell = ws.cell(row=row_idx, column=image_col_idx)
        img_cell.border    = thin_border
        img_cell.alignment = center_align
        if fill:
            img_cell.fill = fill

        # Embed image if filename is present and file exists
        img_filename = row.get('image_filename', '').strip()
        img_path = images_dir / img_filename if img_filename else None

        if img_path and img_path.exists():
            try:
                w, h = fit_image(img_path, IMG_MAX_W, IMG_MAX_H)
                xl_img = XLImage(str(img_path))
                xl_img.width  = w
                xl_img.height = h

                # Calculate anchor offset to center image in cell
                col_letter = get_column_letter(image_col_idx)
                col_width_px = int(ws.column_dimensions[col_letter].width * 7.5)
                row_height_px = ROW_HEIGHT_PX
                x_offset = max(0, (col_width_px - w) // 2)
                y_offset = max(0, (row_height_px - h) // 2)

                xl_img.anchor = f"{get_column_letter(image_col_idx)}{row_idx}"
                xl_img.left   = x_offset
                xl_img.top    = y_offset  # openpyxl uses EMU internally but accepts px here

                ws.add_image(xl_img)
            except Exception as e:
                img_cell.value = f"Error: {e}"
        elif row.get('status') == 'not_found':
            img_cell.value      = 'Not found'
            img_cell.font       = Font(name='Arial', size=9, color='999999', italic=True)
            img_cell.alignment  = center_align
        elif row.get('status') == 'skipped_blank':
            img_cell.value      = 'Skipped'
            img_cell.font       = Font(name='Arial', size=9, color='999999', italic=True)
            img_cell.alignment  = center_align

        # Set row height to fit images
        ws.row_dimensions[row_idx].height = ROW_HEIGHT_PX * 0.75  # pts

    # Freeze header row
    ws.freeze_panes = 'A2'

    output_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(str(output_path))
    found = sum(1 for r in rows if r.get('status') == 'found')
    return len(rows), found


def main():
    parser = argparse.ArgumentParser(description='Convert results CSV + images to Excel with embedded images.')
    parser.add_argument('--csv',    default='output/results.csv',              help='Path to results.csv')
    parser.add_argument('--images', default='output/images',                   help='Path to images folder')
    parser.add_argument('--out',    default='output/assets_with_images.xlsx',  help='Output .xlsx path')
    args = parser.parse_args()

    try:
        total, found = build_xlsx(Path(args.csv), Path(args.images), Path(args.out))
    except (FileNotFoundError, ValueError) as e:
        print(f"Error: {e}")
        return 1
    print(f"Done. Saved to: {args.out}")
    print(f"Rows written: {total}")
    print(f"Images embedded: {found}/{total}")
    return 0


if __name__ == '__main__':
    import sys
    sys.exit(main())
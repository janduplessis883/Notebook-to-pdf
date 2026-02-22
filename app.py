import io
import hashlib
import time
import base64
import re
import zipfile
from pathlib import Path

import nbformat
import streamlit as st
from nbconvert.exporters import HTMLExporter, MarkdownExporter
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Image as PDFImage
from reportlab.platypus import Paragraph, Preformatted, SimpleDocTemplate, Spacer


HTML_IMG_DATA_URI_RE = re.compile(
    r'<img[^>]*src=["\'](data:image/[^"\']+)["\'][^>]*>',
    flags=re.IGNORECASE,
)
MD_IMG_DATA_URI_RE = re.compile(
    r'!\[[^\]]*\]\((data:image/[^)]+)\)',
    flags=re.IGNORECASE,
)


def decode_data_image_uri(uri):
    if not uri.startswith("data:image/") or ";base64," not in uri:
        return None, None
    header, b64_data = uri.split(",", 1)
    mime = header.split(";")[0].split(":", 1)[-1].lower()
    try:
        return mime, base64.b64decode(b64_data)
    except Exception:
        return None, None


def mime_to_extension(mime):
    if mime == "image/png":
        return "png"
    if mime in {"image/jpeg", "image/jpg"}:
        return "jpg"
    if mime == "image/gif":
        return "gif"
    return "bin"


def add_pdf_image(flowables, image_bytes, max_width=520, max_height=700):
    try:
        img = PDFImage(io.BytesIO(image_bytes))
        width = float(img.imageWidth)
        height = float(img.imageHeight)
        if width <= 0 or height <= 0:
            return
        scale = min(max_width / width, max_height / height, 1.0)
        img.drawWidth = width * scale
        img.drawHeight = height * scale
        flowables.append(img)
        flowables.append(Spacer(1, 8))
    except Exception:
        flowables.append(Paragraph("Image output could not be rendered.", getSampleStyleSheet()["Italic"]))
        flowables.append(Spacer(1, 8))


def extract_markdown_data_uri_images(source):
    image_payloads = []

    def html_replace(match):
        uri = match.group(1)
        mime, image_bytes = decode_data_image_uri(uri)
        if image_bytes:
            image_payloads.append((mime, image_bytes))
        return "[Embedded image]"

    def md_replace(match):
        uri = match.group(1)
        mime, image_bytes = decode_data_image_uri(uri)
        if image_bytes:
            image_payloads.append((mime, image_bytes))
        return "![Embedded image](embedded-image)"

    cleaned = HTML_IMG_DATA_URI_RE.sub(html_replace, source)
    cleaned = MD_IMG_DATA_URI_RE.sub(md_replace, cleaned)
    return cleaned, image_payloads


def notebook_to_html(nb_node):
    exporter = HTMLExporter()
    exporter.template_name = "lab"
    html, _ = exporter.from_notebook_node(nb_node)
    return html


def notebook_to_markdown(nb_node):
    exporter = MarkdownExporter()
    markdown, _ = exporter.from_notebook_node(nb_node)
    return markdown


def notebook_to_markdown_with_assets(nb_node, base_name):
    raw_markdown = notebook_to_markdown(nb_node)
    assets = {}
    counter = 1

    def replace_uri_with_file(match):
        nonlocal counter
        uri = match.group(1)
        mime, image_bytes = decode_data_image_uri(uri)
        if not image_bytes:
            return match.group(0)
        ext = mime_to_extension(mime)
        asset_name = f"{base_name}_assets/image_{counter}.{ext}"
        counter += 1
        assets[asset_name] = image_bytes
        if match.re is HTML_IMG_DATA_URI_RE:
            return match.group(0).replace(uri, asset_name)
        return match.group(0).replace(uri, asset_name)

    markdown_with_assets = HTML_IMG_DATA_URI_RE.sub(replace_uri_with_file, raw_markdown)
    markdown_with_assets = MD_IMG_DATA_URI_RE.sub(replace_uri_with_file, markdown_with_assets)
    return markdown_with_assets, assets


def build_markdown_assets_zip(markdown_text, markdown_filename, assets):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(markdown_filename, markdown_text.encode("utf-8"))
        for path, image_bytes in assets.items():
            zf.writestr(path, image_bytes)
    buffer.seek(0)
    return buffer.getvalue()


def notebook_to_pdf_bytes(nb_node):
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=letter,
        leftMargin=36,
        rightMargin=36,
        topMargin=36,
        bottomMargin=36,
        title=nb_node.metadata.get("title", "Notebook Export"),
    )
    styles = getSampleStyleSheet()
    flowables = []

    flowables.append(Paragraph("Jupyter Notebook Export", styles["Title"]))
    flowables.append(Spacer(1, 12))

    for idx, cell in enumerate(nb_node.cells, start=1):
        cell_type = cell.get("cell_type", "unknown")
        flowables.append(Paragraph(f"Cell {idx}: {cell_type}", styles["Heading4"]))
        flowables.append(Spacer(1, 6))

        source = cell.get("source", "").rstrip()
        if len(source) > 12000:
            source = source[:12000] + "\n\n[...truncated for PDF export...]"
        if source:
            if cell_type == "markdown":
                cleaned_source, markdown_images = extract_markdown_data_uri_images(source)
                if cleaned_source.strip():
                    flowables.append(
                        Preformatted(cleaned_source, styles["Code"], maxLineLength=100)
                    )
                    flowables.append(Spacer(1, 8))
                for _, image_bytes in markdown_images:
                    add_pdf_image(flowables, image_bytes)
            else:
                flowables.append(
                    Preformatted(source, styles["Code"], maxLineLength=100)
                )
                flowables.append(Spacer(1, 8))

        if cell_type == "code":
            outputs = cell.get("outputs", [])
            text_outputs = []
            for output in outputs:
                output_type = output.get("output_type")
                if output_type == "stream":
                    text_outputs.append(output.get("text", ""))
                elif output_type in {"execute_result", "display_data"}:
                    image_png = output.get("data", {}).get("image/png")
                    image_jpeg = output.get("data", {}).get("image/jpeg")
                    if image_png:
                        payload = "".join(image_png) if isinstance(image_png, list) else image_png
                        _, image_bytes = decode_data_image_uri(f"data:image/png;base64,{payload}")
                        if image_bytes:
                            add_pdf_image(flowables, image_bytes)
                    elif image_jpeg:
                        payload = "".join(image_jpeg) if isinstance(image_jpeg, list) else image_jpeg
                        _, image_bytes = decode_data_image_uri(f"data:image/jpeg;base64,{payload}")
                        if image_bytes:
                            add_pdf_image(flowables, image_bytes)
                    text_output = output.get("data", {}).get("text/plain")
                    if text_output:
                        if isinstance(text_output, list):
                            text_outputs.append("".join(text_output))
                        else:
                            text_outputs.append(str(text_output))
                elif output_type == "error":
                    traceback = output.get("traceback", [])
                    text_outputs.append("\n".join(traceback))

            if text_outputs:
                combined_output = "\n".join(text_outputs)
                if len(combined_output) > 12000:
                    combined_output = combined_output[:12000] + "\n\n[...truncated for PDF export...]"
                flowables.append(Paragraph("Output", styles["Italic"]))
                flowables.append(
                    Preformatted(combined_output, styles["Code"], maxLineLength=100)
                )
                flowables.append(Spacer(1, 8))

    doc.build(flowables)
    buffer.seek(0)
    return buffer.getvalue()


@st.cache_data(show_spinner=False)
def convert_notebook(file_bytes, base_name):
    notebook_text = file_bytes.decode("utf-8")
    nb_node = nbformat.reads(notebook_text, as_version=4)
    html_content = notebook_to_html(nb_node)
    markdown_content = notebook_to_markdown(nb_node)
    markdown_with_assets, markdown_assets = notebook_to_markdown_with_assets(nb_node, base_name)
    markdown_zip = build_markdown_assets_zip(
        markdown_with_assets, f"{base_name}.md", markdown_assets
    )
    pdf_content = notebook_to_pdf_bytes(nb_node)
    return html_content, markdown_content, markdown_with_assets, markdown_zip, pdf_content


st.set_page_config(page_title="Notebook Converter", page_icon="📓", layout="centered")

st.title("Notebook to HTML, Markdown, and PDF")
st.write(
    "Upload a Jupyter Notebook (`.ipynb`) and download converted HTML, Markdown, and PDF files."
)

col_left, col_right = st.columns(2)
with col_left:
    show_debug = st.toggle("Show debug info", value=False)
with col_right:
    if st.button("Clear conversion cache"):
        st.cache_data.clear()
        st.success("Conversion cache cleared.")

uploaded_file = st.file_uploader(
    "Upload notebook",
    type=["ipynb"],
    accept_multiple_files=False,
    help="Only .ipynb files are supported.",
)

if uploaded_file is not None:
    try:
        file_bytes = uploaded_file.getvalue()
        file_hash = hashlib.sha256(file_bytes).hexdigest()
        base_name = Path(uploaded_file.name).stem

        started_at = time.perf_counter()
        with st.spinner("Converting notebook..."):
            (
                html_content,
                markdown_content,
                markdown_with_assets,
                markdown_zip,
                pdf_content,
            ) = convert_notebook(file_bytes, base_name)
        elapsed_seconds = time.perf_counter() - started_at

        st.success("Conversion complete.")
        st.caption(f"Notebook hash: `{file_hash[:12]}` (cached conversion enabled)")
        st.caption(f"Conversion time: `{elapsed_seconds:.2f}s`")

        st.download_button(
            label="Download HTML",
            data=html_content.encode("utf-8"),
            file_name=f"{base_name}.html",
            mime="text/html",
            key=f"download_html_{file_hash}",
        )
        st.download_button(
            label="Download Markdown",
            data=markdown_content.encode("utf-8"),
            file_name=f"{base_name}.md",
            mime="text/markdown",
            key=f"download_md_{file_hash}",
        )
        st.download_button(
            label="Download Markdown + Assets (ZIP)",
            data=markdown_zip,
            file_name=f"{base_name}_markdown_assets.zip",
            mime="application/zip",
            key=f"download_md_assets_zip_{file_hash}",
        )
        st.download_button(
            label="Download PDF",
            data=pdf_content,
            file_name=f"{base_name}.pdf",
            mime="application/pdf",
            key=f"download_pdf_{file_hash}",
        )

        if show_debug:
            st.subheader("Debug Info")
            st.write(f"Uploaded notebook size: `{len(file_bytes):,}` bytes")
            st.write(f"HTML output size: `{len(html_content.encode('utf-8')):,}` bytes")
            st.write(f"Markdown output size: `{len(markdown_content.encode('utf-8')):,}` bytes")
            st.write(
                f"Markdown+assets output size: `{len(markdown_with_assets.encode('utf-8')):,}` bytes "
                f"(ZIP: `{len(markdown_zip):,}` bytes)"
            )
            st.write(f"PDF output size: `{len(pdf_content):,}` bytes")

        preview_limit = 20000
        preview_text = markdown_content[:preview_limit]
        if len(markdown_content) > preview_limit:
            preview_text += "\n\n[...preview truncated...]"

        with st.expander("Preview Markdown", expanded=False):
            st.text_area(
                "Markdown preview",
                value=preview_text,
                height=320,
                disabled=True,
                label_visibility="collapsed",
            )

        with st.expander("Preview HTML", expanded=False):
            st.html(html_content)

    except Exception as exc:
        st.error(f"Failed to process notebook: {exc}")

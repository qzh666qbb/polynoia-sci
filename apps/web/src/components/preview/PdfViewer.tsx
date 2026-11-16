/** PdfViewer — in-app PDF rendering via pdf.js (lazy-loaded).
 *
 * Byte-based like WorkbookPreview: fetches the PDF from `src` itself, renders
 * one page at a time fit to the container width, with prev/next navigation.
 * Used by the right-rail file preview (.pdf) and the literature library.
 */
import { ChevronLeft, ChevronRight, Download, FileX2, Loader2 } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { t } from "../../lib/i18n";
import { useStore } from "../../store";

type PdfDoc = {
	numPages: number;
	getPage: (n: number) => Promise<PdfPage>;
	destroy: () => Promise<void>;
};
type PdfPage = {
	getViewport: (opts: { scale: number }) => { width: number; height: number };
	render: (opts: {
		canvasContext: CanvasRenderingContext2D;
		viewport: { width: number; height: number };
	}) => { promise: Promise<void>; cancel: () => void };
};

export function PdfViewer({
	src,
	fileName,
	initialPage,
}: {
	src: string;
	fileName?: string;
	initialPage?: number;
}) {
	const lang = useStore((s) => s.lang);
	const containerRef = useRef<HTMLDivElement | null>(null);
	const canvasRef = useRef<HTMLCanvasElement | null>(null);
	const [doc, setDoc] = useState<PdfDoc | null>(null);
	const [page, setPage] = useState(initialPage ?? 1);
	const initialPageRef = useRef(initialPage);
	initialPageRef.current = initialPage;
	const [width, setWidth] = useState<number | null>(null);
	const [err, setErr] = useState<string | null>(null);
	const renderTaskRef = useRef<{ cancel: () => void } | null>(null);

	useEffect(() => {
		const el = containerRef.current;
		if (!el) return;
		const measure = () => setWidth(Math.max(240, el.clientWidth - 24));
		measure();
		const ro = new ResizeObserver(measure);
		ro.observe(el);
		return () => ro.disconnect();
	}, []);

	useEffect(() => {
		let alive = true;
		let loaded: PdfDoc | null = null;
		setDoc(null);
		setErr(null);
		setPage(initialPageRef.current ?? 1);
		(async () => {
			const pdfjs = await import("pdfjs-dist");
			const workerUrl = (
				await import("pdfjs-dist/build/pdf.worker.min.mjs?url")
			).default;
			pdfjs.GlobalWorkerOptions.workerSrc = workerUrl;
			const res = await fetch(src);
			if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
			const data = await res.arrayBuffer();
			const task = pdfjs.getDocument({ data });
			loaded = (await task.promise) as unknown as PdfDoc;
			if (alive) setDoc(loaded);
			else void loaded.destroy();
		})().catch((e) => {
			if (alive) setErr(String(e?.message ?? e));
		});
		return () => {
			alive = false;
			if (loaded) void loaded.destroy();
		};
	}, [src]);

	useEffect(() => {
		if (initialPage != null && initialPage >= 1) setPage(initialPage);
	}, [initialPage]);

	useEffect(() => {
		if (doc) setPage((p) => Math.min(Math.max(1, p), doc.numPages));
	}, [doc]);

	useEffect(() => {
		if (!doc || !width || !canvasRef.current) return;
		let alive = true;
		(async () => {
			const p = await doc.getPage(page);
			if (!alive || !canvasRef.current) return;
			const base = p.getViewport({ scale: 1 });
			const scale = width / base.width;
			const viewport = p.getViewport({ scale });
			const canvas = canvasRef.current;
			const dpr = window.devicePixelRatio || 1;
			canvas.width = Math.floor(viewport.width * dpr);
			canvas.height = Math.floor(viewport.height * dpr);
			canvas.style.width = `${Math.floor(viewport.width)}px`;
			canvas.style.height = `${Math.floor(viewport.height)}px`;
			const ctx = canvas.getContext("2d");
			if (!ctx) return;
			ctx.scale(dpr, dpr);
			renderTaskRef.current?.cancel();
			const task = p.render({ canvasContext: ctx, viewport });
			renderTaskRef.current = task;
			await task.promise;
		})().catch((e) => {
			if (alive && String(e?.name) !== "RenderingCancelledException") {
				setErr(String(e?.message ?? e));
			}
		});
		return () => {
			alive = false;
		};
	}, [doc, page, width]);

	if (err) {
		return (
			<div className="h-full grid place-items-center bg-[var(--color-surface-2)] px-6">
				<div className="text-center max-w-[320px]">
					<FileX2 size={28} className="text-[var(--color-fg-4)] mx-auto mb-3" />
					<div className="text-[13px] font-medium text-[var(--color-fg)] mb-1 truncate">
						{fileName ?? "PDF"}
					</div>
					<div className="text-[11px] text-[var(--color-fg-3)] mb-3 break-all">
						{t("cannotPreview", lang)}
						{err}
					</div>
					<a
						href={src}
						download={fileName ?? true}
						className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-[var(--color-accent)] text-white text-[12px] hover:bg-[var(--color-accent-dim)] transition-colors"
					>
						<Download size={12} /> {t("download", lang)}
					</a>
				</div>
			</div>
		);
	}

	const numPages = doc?.numPages ?? 1;

	return (
		<div
			ref={containerRef}
			className="h-full w-full flex flex-col bg-[var(--color-surface-2)]"
		>
			<div className="flex items-center justify-center gap-3 px-3 py-1.5 border-b border-[var(--color-line)] bg-[var(--color-surface)] text-[12px] text-[var(--color-fg-2)] flex-shrink-0">
				<button
					type="button"
					disabled={!doc || page <= 1}
					onClick={() => setPage((p) => Math.max(1, p - 1))}
					title={t("pdfPrevPage", lang)}
					aria-label={t("pdfPrevPage", lang)}
					className="p-1 rounded-md hover:bg-[var(--color-surface-3)] disabled:opacity-30 transition-colors"
				>
					<ChevronLeft size={14} />
				</button>
				<span className="tabular-nums">
					{doc ? `${page} / ${doc.numPages}` : "…"}
				</span>
				<button
					type="button"
					disabled={!doc || page >= doc.numPages}
					onClick={() => setPage((p) => Math.min(numPages, p + 1))}
					title={t("pdfNextPage", lang)}
					aria-label={t("pdfNextPage", lang)}
					className="p-1 rounded-md hover:bg-[var(--color-surface-3)] disabled:opacity-30 transition-colors"
				>
					<ChevronRight size={14} />
				</button>
			</div>
			<div className="flex-1 overflow-auto grid place-items-start justify-center p-3">
				{!doc ? (
					<div className="w-full grid place-items-center py-10 text-[12px] text-[var(--color-fg-3)]">
						<Loader2 size={14} className="animate-spin" />
					</div>
				) : (
					<canvas ref={canvasRef} className="shadow-md bg-white" />
				)}
			</div>
		</div>
	);
}
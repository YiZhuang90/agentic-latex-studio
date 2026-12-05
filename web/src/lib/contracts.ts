export type Rect = [number, number, number, number];
export type BBox = [number, number, number, number];
export type Word = [number, number, number, number, string, boolean?];
export type Size = [number, number];
export type MathMacro = string | { body: string; args: number; optional_default?: string; delimited?: boolean };
export interface MathSource {
  math_delim?: [string, string];
  math_inner?: string;
  math_macros?: Record<string, MathMacro>;
  math_env?: string;
  math_label?: string | null;
  math_numbered?: boolean;
  math_tag?: string;
  math_meta_spans?: Partial<Record<"label" | "tag", [number, number]>>;
}
export type OutlineEntry = [number, string, number];

export interface RenderedRemark {
  id: string;
  file: string;
  line: number;
  text: string;
  page: number;
  rects_bp: BBox[];
  union_box_bp: BBox;
  has_non_ascii_fallback?: boolean;
}
export interface RenderedFigure {
  id: string;
  file: string;
  line: number;
  path: string;
  page: number;
  box_bp: BBox;
  textwidth_bp: number;
  width_value: number | null;
  width_unit: string | null;
  current_ratio: number;
  options_raw: string;
}
export type InsertKind = "cite" | "ref" | "inline_math" | "display_math" | "figure" | "remark";
export interface InsertAnchor {
  file: string;
  line: number;
  anchor_preview: string;
  inline_char_offset?: number;
  source_sha256?: string;
  block_after_line?: number;
  available_cites?: CiteOption[];
  available_labels?: LabelOption[];
  math_macros?: MathSource["math_macros"];
  available_figures?: string[];
}
export interface PdfLineMetric {
  text: string;
  x0_bp: number;
  x1_bp: number;
  y0_bp: number;
  y1_bp: number;
  baseline_y_bp: number;
  width_bp: number;
  char_xs_bp?: number[];
  char_rights_bp?: number[];
  text_band_bp?: [number, number];
}
export type HeadingDepth = 0 | 1 | 2 | 3;

interface HeadingContext {
  heading_level?: HeadingDepth;
  preceding_heading_level?: HeadingDepth;
  has_child_headings?: boolean;
}

export interface ParagraphEditAnchor extends HeadingContext, MathSource {
  direct_editable: boolean;
  direct_edit_reason?: string;
  file: string;
  line: number;
  source_sha256?: string;
  edit_span: [number, number] | { start: number; end: number };
  byte_span?: [number, number];
  line_ending?: "\r\n";
  paragraph_break_tail?: string;
  tex_snippet: string;
  paragraph_box_bp: BBox;
  pdf_lines?: PdfLineMetric[];
  clicked_line_index?: number;
  clicked_char_in_line?: number;
  first_baseline_y_bp?: number;
  font_ascent_bp?: number;
  font_size_bp: number;
  line_height_bp: number;
  median_line_h_bp?: number;
  line_count?: number;
  last_line_width_ratio?: number;
  first_line_indent_bp: number;
  caret_text_offset: number;
  is_page_slice?: boolean;
  block_kind?: "prose" | "heading" | "caption" | "title" | "metadata" | "cell" | "math";
  semantic_kind?: Anchor["semantic_kind"];
  is_citation?: boolean;
  cite_cmd?: string;
  cite_keys?: string[];
  is_cross_ref?: boolean;
  ref_items?: RefItem[];
  rects_bp?: Rect[];
  selected_text?: string;
  prefix_text?: string;
  prefix_weight?: "bold" | "normal";
  prefix_style?: "italic" | "normal";
  font_weight?: "bold" | "normal";
  font_style?: "italic" | "normal";
  text_align?: "center" | "left" | "justify";
  available_cites?: CiteOption[];
  available_labels?: LabelOption[];
  style_context?: StyleContext;
}

export interface DocumentState {
  tex_path: string;
  doc_mode: "normal" | "diff";
  build_id: string | null;
  normal_build_id: string | null;
  turbo_revision?: number;
  turbo_preserve_preview?: boolean;
  diff_build_id: string | null;
  page_count: number;
  target_journal?: string;
  document_class?: string;
  document_class_options?: string[];
  page_limit?: number | null;
  page_sizes_bp?: Size[];
  page_fps?: string[];
  timing_ms: number;
  pass_count: number;
  used_fmt: boolean;
  workshop_conflict_warning: string | null;
  show_remarks?: boolean;
  turbo_remarks?: boolean;
  remarks_count?: number;
  rendered_remarks?: RenderedRemark[];
  rendered_figures?: RenderedFigure[];
}
export interface SourceLocation {
  file: string | null;
  line: number | null;
}
export interface Diagnostic extends SourceLocation { message: string }
export interface WarningItem extends SourceLocation {
  message: string;
  fix_kind?: "auto" | "agent" | "readonly_notice";
  auto_fix_id?: string;
}
export interface OverfullBox extends SourceLocation { line_end: number | null; excess_pt: number }
export interface Diagnostics {
  error_count: number;
  warnings_count: number;
  errors: Diagnostic[];
  first_error: Diagnostic | null;
  overfull_boxes: OverfullBox[];
  undefined_citations: string[];
  undefined_refs: string[];
  warnings?: WarningItem[];
}
export type ProofreadCategory = "typo" | "duplication" | "grammar" | "latex_punct";
export interface ProofreadIssue {
  id: string;
  category: ProofreadCategory;
  file: string;
  line: number;
  span: [number, number];
  source_sha256: string;
  original: string;
  replacement: string;
  message: string;
}
export interface ProofreadResponse {
  status: "ok" | "local_only" | "error" | "already_cached" | "prepared" | "running";
  model_used?: string;
  uncached_count?: number;
  cached_chunks: number;
  scanned_chunks?: number;
  issues: ProofreadIssue[];
  job_id?: string;
  bg_prompt?: string;
  done?: boolean;
  published_count?: number;
  error?: string;
}
export interface AgentFixItem {
  kind: string;
  file?: string;
  line?: number;
  message: string;
}
export interface LocalReplacementItem {
  target_file: string;
  source_sha256: string;
  edit_span: [number, number];
  original_snippet: string;
  replacement: string;
}
export interface FixDiagnosticsResponse {
  applied_count: number;
  agent_prompt: string;
  compile_fix_prompt?: string;
  build?: Record<string, unknown> | null;
}
export interface Projection {
  page: number | null;
  rects_bp: Rect[];
  resolved_line_range: [number, number] | null;
}
export interface Focus {
  seq: number;
  build_id: string;
  page: number;
  rects_bp: Rect[];
  note: string;
}
export interface CiteOption {
  key: string;
  label: string;
  title?: string;
}
export type LabelCategory = "fig" | "tab" | "eq" | "sec" | "other";
export interface RefItem {
  index: number;
  span_in_phrase: [number, number];
  prefix: string;
  cmd: string;
  key: string;
  number?: string;
  target_page?: number;
  category: LabelCategory;
  title?: string;
  file?: string;
  line?: number;
}
export interface LabelOption {
  key: string;
  number?: string;
  target_page?: number;
  category: LabelCategory;
  title?: string;
  file?: string;
  line?: number;
}
export interface StyleContext {
  outer_span: [number, number];
  outer_tex: string;
  bold: boolean;
  italic: boolean;
  italic_cmd?: "emph" | "textit";
  underline: boolean;
  strike: boolean;
  color: string;
  color_syntax?: "textcolor" | "color_group";
  is_note: boolean;
}
export interface Anchor extends HeadingContext, MathSource {
  editable?: boolean;
  direct_editable?: boolean;
  direct_edit_reason?: string;
  edit_span?: [number, number];
  phrase_span?: [number, number];
  phrase_byte_span?: [number, number];
  outer_byte_span?: [number, number];
  phrase_tex?: string;
  is_math?: boolean;
  is_citation?: boolean;
  cite_cmd?: string;
  cite_keys?: string[];
  available_cites?: CiteOption[];
  is_cross_ref?: boolean;
  ref_items?: RefItem[];
  available_labels?: LabelOption[];
  style_context?: StyleContext;
  heading?: { command: "section" | "subsection" | "subsubsection"; span: [number, number]; tex: string; body: string };
  file: string;
  file_uri: string;
  line_start: number;
  line_end: number;
  tex_snippet: string;
  context_before?: string;
  context_after?: string;
  selected_text: string;
  source_sha256: string;
  confidence: number;
  build_id: string;
  crop_data_uri?: string;
  crop_box_bp?: Rect;
  semantic_kind?: "math" | "cite" | "ref";
  rects_bp?: Rect[];
}
export interface Annotation extends Partial<Anchor>, Partial<Projection> {
  id: string;
  tex_file?: string;
  line?: number;
  comment?: string;
  note?: string;
  instruction?: string;
  status?: string;
  resolved?: boolean;
  author?: string;
  pdf_subtype?: "Highlight" | "Text" | "FreeText" | "Square" | "StrikeOut" | "Underline" | "Squiggly";
  pdf_page?: number;
  rect_bp?: BBox;
}
export interface ImportPdfAnnotationsResponse {
  imported_count: number;
  skipped_count: number;
  annotations: Annotation[];
  cancelled?: boolean;
}
export interface CheckpointEntry {
  id: string;
  epoch_ms: number;
  created_at: string;
  kind: "baseline" | "pre_agent" | "agent" | "auto" | "manual" | "restore_backup";
  label: string;
  label_auto: boolean;
  main_rel: string;
  source_sha256: string | null;
  tree_sha256: string;
  build_id: string | null;
  prev_id: string | null;
  stats: { added_lines: number; deleted_lines: number };
  file_count: number;
  changed_files: string[];
  deleted_rels: string[];
  skipped_rels: string[];
}
export interface CheckpointListResponse {
  checkpoints_seq: number;
  head_id: string | null;
  current_tree_sha256: string;
  entries: CheckpointEntry[];
}
export interface RestorePreview {
  checkpoint: CheckpointEntry;
  overwrite_files: string[];
  dirty_current: boolean;
}
export interface StateStamp {
  checkpoints_seq?: number;
  checkpoint_head_id?: string | null;
  checkpoint_count?: number;
  state_seq: number;
  changed: boolean;
  stale_source: boolean;
  build_in_progress: boolean;
  compiling?: boolean;
  busy?: boolean;
}
export interface ProjectSummary {
  project_dir: string;
  project_name: string;
  main_tex: string;
  main_tex_abs?: string;
  main_rel: string;
  target_journal?: string;
  updated_at?: string;
}
export interface AgyProjectItem {
  project_dir: string;
  project_name: string;
  source: "agy" | "studio" | "local";
  has_manifest: boolean;
  main_tex?: string;
  main_rel?: string;
  target_journal?: string;
  tex_count: number;
}
export interface ProjectListResponse {
  projects: ProjectSummary[];
  agy_projects?: AgyProjectItem[];
  default_parent: string;
}
export type TurboHealth = {
  turbo_available: boolean;
  turbo_status: "ready" | "checking" | "offline";
  detail: string;
};

export interface StudioState extends StateStamp {
  backend_api_version?: number;
  turbo_available?: boolean;
  turbo_active?: boolean;
  can_undo?: boolean;
  can_redo?: boolean;
  undo_count?: number;
  redo_count?: number;
  available_tex_files: string[];
  recent_tex_files?: string[];
  workspace_dir?: string | null;
  has_project_file?: boolean;
  projects?: ProjectSummary[];
  active_doc: DocumentState | null;
  diagnostics: Diagnostics | null;
  layout_alerts?: LayoutAlert[];
  outline?: OutlineEntry[];
  annotations?: Annotation[];
  focus_target: Focus | null;
  text_layer?: Word[][] | null;
  show_remarks?: boolean;
  remarks_count?: number;
  rendered_remarks?: RenderedRemark[];
  rendered_figures?: RenderedFigure[];
}
export interface TurboEditFrameResponse {
  ok: boolean;
  turbo?: boolean;
  build_id?: string | null;
  reason?: string;
  undo_count?: number;
  redo_count?: number;
  show_remarks?: boolean;
  rendered_remarks?: RenderedRemark[];
  rendered_figures?: RenderedFigure[];
  remarks_count?: number;
  state_seq?: number;
  page?: number;
  png_b64?: string;
  dpi?: number;
  /** The [y0, y1] page-point strip in png_b64, or null for a whole page. */
  band_bp?: [number, number] | null;
  /** The [y0, y1] range covered by partial text_lines. */
  text_band_bp?: [number, number];
  /** Integer pixel rows [y0, y1] of the strip within the page raster at `dpi`. */
  band_px?: [number, number] | null;
  /** Page raster size [width, height] in pixels at `dpi`. */
  page_px?: [number, number] | null;
  /** Structural edit (heading/section/figure/equation): pages after this one need fresh renders. */
  invalidate_after_page?: number | null;
  structural_change?: boolean;
  page_height_bp?: number;
  elapsed_ms?: number;
  render_ms?: number;
  text_ms?: number;
  page_count?: number;
  text_lines?: PdfLineMetric[];
  source_sha256?: string;
  byte_len?: number;
  delta_bytes?: number;
  turbo_revision?: number;
  edit_applied?: boolean;
  error?: string;
}
export interface LayoutAlert {
  kind: string;
  severity: "warning" | "info";
  page: number;
  crop_box_bp: Rect;
  fingerprint: string;
  message: string;
}
export type SuperpowerMode = "checkup_all" | "checkup_visual" | "checkup_figure" | "checkup_symbol"
  | "checkup_dimension" | "gatekeeper" | "citation_claim" | "citation_audit";
export interface SuperpowerPacket {
  packet_id: string;
  title: string;
  user_prompt: string;
  sections: string[];
}
export interface Raster {
  build_id: string;
  page: number;
  page_fp: string;
  width_px: number;
  height_px: number;
  page_width_bp: number;
  page_height_bp: number;
  clip_bp: Rect | null;
  cache_hit: boolean;
  render_ms: number;
  view_epoch: number;
  data_uri: string;
}
export interface Selection {
  rect: Rect;
  rects?: Rect[];
  anchorRect?: Rect;
  text: string;
  contextBefore?: string;
  contextAfter?: string;
  box: boolean;
  jump: boolean;
  semanticPoint?: [number, number];
}
export type ExportMode = "pdf" | "diff_pdf" | "arxiv_zip" | "source_zip";
export interface ExportResponse {
  status: string;
  mode: ExportMode;
  output_path: string;
  size_bytes: number;
  file_count: number;
  figure_count: number;
  included_files: string[];
  has_bbl: boolean;
  warnings: string[];
}


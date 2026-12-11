export type Role = "admin" | "doctor" | "operator";

export interface User {
  id: string;
  email: string;
  full_name: string;
  role: Role;
  registration_no?: string | null;
}

export interface Message {
  id: string;
  seq: number;
  role: "user" | "assistant" | "doctor" | "system";
  content: string;
  meta: Record<string, any>;
  created_at: string;
}

export type Stage =
  | "identify" | "concern" | "assess" | "analyse" | "recommend" | "approval" | "booking" | "wrap_up" | "done"
  | "handed_over";

export interface Slot {
  room_id: string;
  room_code: string;
  room_name: string;
  starts_at: string;
  ends_at: string;
  label: string;
}

export interface Appointment {
  id?: string;
  procedure: string;
  status: "tentative" | "confirmed" | "deferred" | "cancelled";
  label: string | null;
  starts_at: string | null;
  ends_at: string | null;
  room_name: string | null;
  session_index: number;
  sessions_total: number;
}

export interface UiHints {
  stage: Stage;
  mode: "ai" | "handed_over" | "closed";
  step: number | null;
  steps: number;
  input: "text" | "tel" | "otp" | "date";
  quick_replies: string[];
  question: { id: string; text: string; index: number; total: number; type: string; section: Section | null;
    section_label: string | null } | null;
  sections: SectionProgress[] | null;
  emergency: { message: string; crisis: boolean } | null;
  channel: "clinic" | "online";
  client_first_name: string | null;
  visit_id: string | null;
  programme: string | null;
  session_number: number | null;
  results_available: boolean;
  approval_status: string | null;
  summary_available: boolean;
  history_count?: number;
  unread_messages?: number;
  booking?: { procedure: string; duration_min: number; sessions: number; remaining: number; slots: Slot[] };
}

export interface TurnPayload {
  conversation_id: string;
  messages: Message[];
  ui: UiHints;
  duplicate?: boolean;
}

export type Section = "history" | "prakriti" | "vikriti";
export interface SectionProgress { key: Section; label: string; done: number; total: number }

export type Dosha = "vata" | "pitta" | "kapha";
export interface DoshaSummary {
  prakriti?: { type: string | null; type_label: string | null; percent: Record<Dosha, number>; dominant: Dosha[];
    low_confidence?: boolean };
  vikriti?: { aggravated: Dosha[]; aggravated_label: string; level: Record<Dosha, number>; agni: string | null;
    agni_label: string | null; low_confidence?: boolean };
}

export type PlanKind = "diet" | "lifestyle" | "yoga" | "therapy" | "formulation" | "doctor_consult";

export interface PlanItem {
  catalogue_id: string;
  kind: PlanKind;
  name: string;
  sessions: number | null;
  instructions: string | null;
  reason: string | null;
  price_inr?: number;
}

export interface PlanGroup { kind: PlanKind; label: string; items: Partial<PlanItem>[] }

export interface CatalogueItem {
  id: string;
  kind: PlanKind;
  name: string;
  description?: string;
  default_sessions: number;
  concerns: string[];
  doshas: string[];
  contraindications: string[];
  interactions: string[];
  prescriber_only: boolean;
  price_inr: number;
  usage: string;
}

// ── Follow-up chats ──────────────────────────────────────────────────────────
export interface ThreadMessage {
  id: string;
  seq: number;
  role: "client" | "assistant" | "staff" | "system";
  content: string;
  author: string | null;
  author_role: "doctor" | "clinic team" | null;
  channel: string | null;
  created_at: string;
}

export interface ThreadSummary {
  id: string;
  visit_id: string | null;
  title: string;
  date: string | null;
  mode: "ai" | "staff";
  waiting: boolean;
  unread: number;
  last_message: { role: string; author: string | null; content: string; created_at: string } | null;
  last_message_at: string | null;
}

export interface StaffThread extends ThreadSummary {
  client: { id: string; full_name: string; age: number | null; gender: string | null; mobile: string };
  waiting_since: string | null;
  handover_reason: string | null;
  handover_text: string | null;
  handover_details: string | null;
  assigned_to: string | null;
  visit: { id: string; status: string; programme: string; session_number: number; date: string } | null;
}

export interface ThreadView<T = ThreadSummary> {
  thread: T;
  messages: ThreadMessage[];
}

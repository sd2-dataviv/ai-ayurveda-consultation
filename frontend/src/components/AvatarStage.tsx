import type { RefObject } from "react";
import { VoiceOrb } from "../avatar/VoiceOrb";

interface Props {
  listening: boolean;
  speaking: boolean;
  handedOver: boolean;
  /** The talking avatar's canvas (src/avatar). Always mounted, so the avatar keeps its session. */
  avatarCanvasRef?: RefObject<HTMLCanvasElement>;
  /** Show the talking avatar; otherwise the voice orb (no avatar set up, still connecting, or unavailable). */
  showAvatar?: boolean;
  /** The assistant is working out its reply (the orb turns slowly). */
  thinking?: boolean;
  /** 0..1 voice level for the orb while it speaks. */
  voiceLevel?: () => number;
  /** Voice-only mode: the avatar can't be used, so say so under the orb. */
  voiceOnly?: boolean;
}

// An embedded stream page can replace the orb too (VITE_AVATAR_STREAM_URL); the clinic's AI Avatar service
// (src/avatar) takes precedence when it is set up.
const AVATAR_URL = import.meta.env.VITE_AVATAR_STREAM_URL as string | undefined;

/** The assistant's presence on screen: the talking avatar, an embedded stream, or a voice orb. */
export function AvatarStage({ listening, speaking, handedOver, avatarCanvasRef, showAvatar = false, thinking = false,
  voiceLevel, voiceOnly = false }: Props) {
  const cls = ["mirror", listening && "listening", speaking && "speaking", handedOver && "handed"].filter(Boolean).join(" ");
  return (
    <div className={cls}>
      {avatarCanvasRef && (
        <canvas ref={avatarCanvasRef} className="talking-avatar" hidden={!showAvatar} aria-label="AI assistant" role="img" />
      )}
      {showAvatar ? null : AVATAR_URL ? (
        <iframe src={AVATAR_URL} title="AI assistant" allow="autoplay; microphone" />
      ) : (
        <>
          <VoiceOrb state={speaking ? "speaking" : listening ? "listening" : thinking ? "thinking" : "idle"} level={voiceLevel} />
          {voiceOnly && <span className="voice-chip">Voice only</span>}
        </>
      )}
    </div>
  );
}

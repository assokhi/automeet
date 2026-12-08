// Run by meetbot.py inside the Jitsi page once the bot is in the call. Taps every REMOTE participant's own audio
// track and sends 16 kHz 16-bit mono PCM to Python about twice a second:
//   window.onAudio(participantId, displayName, base64Pcm)
// It never plays anything and never sends anything into the call. Jitsi-specific reads are the first two helpers.
(() => {
  if (window.__actionmicTap) return "already running";

  const remoteAudioTracks = () => (APP.store.getState()["features/base/tracks"] || [])
    .filter(t => !t.local && t.mediaType === "audio" && t.jitsiTrack);
  const nameOf = id => {
    const p = APP.store.getState()["features/base/participants"];
    const r = p && p.remote && p.remote.get && p.remote.get(id);
    return (r && r.name) || (APP.conference.getParticipantDisplayName && APP.conference.getParticipantDisplayName(id))
      || "Unknown";
  };

  const ctx = new AudioContext({ sampleRate: 16000 });   // Chrome resamples each track to what Whisper wants
  const mute = ctx.createGain();
  mute.gain.value = 0;                                    // processors must reach the output to run; keep it silent
  mute.connect(ctx.destination);
  const tapped = new Map();                               // track id -> {src, proc}

  const b64 = pcm => {
    const u = new Uint8Array(pcm.buffer);
    let s = "";
    for (let i = 0; i < u.length; i += 0x8000) s += String.fromCharCode.apply(null, u.subarray(i, i + 0x8000));
    return btoa(s);
  };

  function scan() {
    if (ctx.state !== "running") ctx.resume().catch(() => {});
    const live = new Set();
    for (const t of remoteAudioTracks()) {
      const stream = t.jitsiTrack.getOriginalStream && t.jitsiTrack.getOriginalStream();
      if (!stream) continue;
      const id = stream.id;
      live.add(id);
      if (tapped.has(id)) continue;
      const src = ctx.createMediaStreamSource(stream);
      // ponytail: ScriptProcessorNode is deprecated but needs no extra module file (Jitsi's CSP may block blob:
      // worklets). Upgrade path: AudioWorklet if Chrome removes it.
      const proc = ctx.createScriptProcessor(8192, 1, 1);  // 8192 samples = 0.51 s at 16 kHz
      proc.onaudioprocess = e => {
        const f = e.inputBuffer.getChannelData(0);
        const pcm = new Int16Array(f.length);
        for (let i = 0; i < f.length; i++) pcm[i] = Math.max(-1, Math.min(1, f[i])) * 32767;
        window.onAudio(t.participantId, nameOf(t.participantId), b64(pcm));
      };
      src.connect(proc);
      proc.connect(mute);
      tapped.set(id, { src, proc });
    }
    for (const [id, n] of tapped) {                       // participant left or track replaced
      if (!live.has(id)) { n.src.disconnect(); n.proc.disconnect(); n.proc.onaudioprocess = null; tapped.delete(id); }
    }
  }

  window.__actionmicTap = setInterval(() => { try { scan(); } catch (e) { console.warn("actionmic tap", e); } }, 1000);
  return "started";
})()

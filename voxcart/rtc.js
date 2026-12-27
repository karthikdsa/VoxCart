// The browser only sends SDP and non-authoritative playback telemetry.
const mounts = new WeakMap();
export default function(component) {
  const { parentElement: root, data, setTriggerValue } = component;
  if (mounts.has(root)) {
    const previous = mounts.get(root);
    previous.data = data;
    return previous.cleanup;
  }
  const view = { data };
  mounts.set(root, view);
  const el = id => root.querySelector('#' + id);
  const start = el('start'), end = el('end'), mute = el('mute'), audio = el('remote');
  const status = text => { el('status').textContent = text; };
  let pc, socket, stream, context, frame, progress, timeout;
  let active = false, playback = false, lastVoice, onset, playbackStart, pending = false;
  const send = payload => {
    if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify(payload));
  };
  function close(reason, refresh = true) {
    if (!active) return;
    active = false;
    clearTimeout(progress); clearTimeout(timeout);
    cancelAnimationFrame(frame);
    stream?.getTracks().forEach(t => t.stop());
    context?.close();
    send({kind:'end'});
    pc?.close(); socket?.close();
    audio.srcObject = null;
    start.disabled = false; end.disabled = mute.disabled = true;
    start.textContent = 'Reconnect';
    mute.textContent = 'Mute microphone';
    status(reason);
    if (refresh) setTriggerValue('ended',reason);
  }
  function watchMic() {
    if (!context) return;
    const analyser = context.createAnalyser();
    context.createMediaStreamSource(stream).connect(analyser);
    const buffer = new Uint8Array(512);
    function measure() {
      if (!active) return;
      analyser.getByteTimeDomainData(buffer);
      const energy = buffer.reduce((v,n) => v + (n-128)**2,0) / buffer.length;
      const now=performance.now();
      if (energy>50) {
        if (!lastVoice || now-lastVoice>250) onset=now;
        lastVoice=now;
      }
      frame=requestAnimationFrame(measure);
    }
    measure();
  }
  function played() {
    return playback ? Math.max(0,(audio.currentTime-playbackStart)*1000) : 0;
  }
  async function handle(message) {
    if (!active) return;
    const m=JSON.parse(message.data);
    const now=performance.now();
    if (m.kind==='answer') {
      await pc.setRemoteDescription({type:'answer',sdp:m.sdp});
      status('Connecting audio…');
    } else if (m.kind==='listening') {
      clearTimeout(progress);
      el('customer').textContent='';
      if (playback || m.interrupted) {
        const duration=played();
        audio.muted=true; playback=false;
        const stats={kind:'playback',played_ms:duration,cancel_ms:performance.now()-now};
        if (onset) stats.interruption_ms=now-onset;
        send(stats);
        el('speech').textContent='';
        status('Interrupted · listening');
      } else status('Listening');
    } else if (m.kind==='processing') {
      if (lastVoice) send({kind:'playback',vad_ms:now-lastVoice});
      status('Understanding speech…');
    } else if (m.kind==='partial') el('customer').textContent+=m.text;
    else if (m.kind==='final') {
      el('customer').textContent=m.text;
      clearTimeout(progress);
      progress=setTimeout(()=>status('Checking the request…'),450);
    } else if (m.kind==='result') {
      clearTimeout(progress);
      pending=!!m.pending;
      el('result').textContent=m.text;
      el('speech').textContent='';
      status(pending?'Waiting for staff review':'Response ready');
    } else if (m.kind==='speaking') {
      playbackStart=audio.currentTime; playback=true; audio.muted=false;
      status('Assistant speaking');
    } else if (m.kind==='caption') el('speech').textContent+=m.text;
    else if (m.kind==='stopped') {
      if (playback) send({kind:'playback',played_ms:played()});
      playback=false;
      status('Listening');
    } else if (m.kind==='failure') close(m.text);
  }
  start.onclick=async ()=>{
    if (active) return;
    const reconnect=start.textContent==='Reconnect';
    active=true; pending=false; playback=false;
    start.disabled=true; end.disabled=false; audio.muted=false;
    const session=view.data;
    try {
      if (!window.isSecureContext) throw Error('Use HTTPS or localhost.');
      const url=new URL(session.url);
      if (url.protocol!=='wss:' && !(url.protocol==='ws:' && ['localhost','127.0.0.1'].includes(url.hostname))) throw Error('Secure voice connection required.');
      status('Waiting for microphone access…');
      context=window.AudioContext?new AudioContext():null;
      const input=await navigator.mediaDevices.getUserMedia({audio:{echoCancellation:true,noiseSuppression:true}});
      if (!active) {input.getTracks().forEach(t=>t.stop()); return;}
      stream=input;
      watchMic();
      mute.disabled=false;
      status('Connecting…');
      pc=new RTCPeerConnection();
      const peer=pc;
      pc.ontrack=e=>{
        audio.srcObject=e.streams[0]||new MediaStream([e.track]);
        audio.play().catch(()=>status('Playback blocked. Use the audio play button.'));
      };
      pc.onconnectionstatechange=()=>{
        if(peer!==pc || !active) return;
        if (peer.connectionState==='connected') {clearTimeout(timeout);status('Connected · listening');}
        if (['failed','disconnected'].includes(peer.connectionState)) close('Audio disconnected. Reconnect or switch modes.');
      };
      pc.addTrack(stream.getAudioTracks()[0],stream);
      pc.createDataChannel('oai-events');
      await pc.setLocalDescription(await pc.createOffer());
      if(!active) return;
      timeout=setTimeout(()=>close('Voice connection timed out. Try recorded voice or text.'),25000);
      socket=new WebSocket(session.url);
      const link=socket;
      socket.onopen=()=>send({ticket:session.ticket,sdp:peer.localDescription.sdp,reconnect});
      socket.onmessage=e=>{if(link===socket) handle(e).catch(()=>close('Invalid session. Reconnect to continue.'));};
      socket.onclose=()=>{if(link===socket)close(pending?'Review pending. Audio session closed.':'Voice session ended. Reconnect or switch modes.');};
      socket.onerror=()=>{if(link===socket)close('Voice service unavailable. Use recorded voice or text.');};
    } catch(e) {
      close(e.name==='NotAllowedError'?'Microphone permission denied. Use recorded audio or text.':'Could not start voice. Check microphone access and HTTPS.');
    }
  };
  mute.onclick=()=>{
    const track=stream.getAudioTracks()[0];
    track.enabled=!track.enabled;
    mute.textContent=track.enabled?'Mute microphone':'Unmute microphone';
    status(track.enabled?'Listening':'Microphone muted');
  };
  end.onclick=()=>close('Conversation ended.');
  view.cleanup=()=>{close('Disconnected',false); mounts.delete(root);};
  return view.cleanup;
}


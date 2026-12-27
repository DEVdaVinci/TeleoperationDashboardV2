interface ClipVideo extends HTMLVideoElement {
  captureStream(): MediaStream
}

function waitForIce(peer: RTCPeerConnection, signal: AbortSignal) {
  return new Promise<void>((resolve, reject) => {
    function check() {
      if (peer.iceGatheringState === 'complete') {
        cleanup()
        resolve()
      }
    }
    function abort() {
      cleanup()
      reject(signal.reason)
    }
    function cleanup() {
      signal.removeEventListener('abort', abort)
      peer.removeEventListener('icegatheringstatechange', check)
    }
    signal.addEventListener('abort', abort, { once: true })
    peer.addEventListener('icegatheringstatechange', check)
    if (signal.aborted) abort()
    else check()
  })
}

/** Send the original video track. Any mirroring belongs on the preview element only. */
export async function capture(
  source: 'webcam' | File, token: string, video: HTMLVideoElement,
  signal: AbortSignal, onError: (message: string) => void,
): Promise<void> {
  signal.throwIfAborted()
  const life = new AbortController()
  let socket: WebSocket | undefined
  let peer: RTCPeerConnection | undefined
  let url: string | undefined
  let track: MediaStreamTrack | undefined
  video.muted = true
  video.playsInline = true

  function release() {
    signal.removeEventListener('abort', release)
    life.abort()
    socket?.close()
    peer?.close()
    track?.stop()
    video.pause()
    video.srcObject = null
    video.removeAttribute('src')
    video.load()
    if (url) URL.revokeObjectURL(url)
  }
  signal.addEventListener('abort', release, { once: true })

  try {
    if (source === 'webcam') {
      if (!navigator.mediaDevices?.getUserMedia) throw Error('Use localhost for camera access.')
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: false,
        video: { width: { ideal: 960 }, height: { ideal: 540 }, frameRate: { ideal: 20, max: 30 } },
      })
      if (signal.aborted) {
        stream.getTracks().forEach(t => t.stop())
        signal.throwIfAborted()
      }
      video.srcObject = stream
      track = stream.getVideoTracks()[0]
      await video.play()
    } else {
      video.src = url = URL.createObjectURL(source)
      await video.play()
      signal.throwIfAborted()
      if (!('captureStream' in video)) throw Error('Local clips require Chrome or Edge.')
      track = (video as ClipVideo).captureStream().getVideoTracks()[0]
    }
    signal.throwIfAborted()
    if (!track || track.readyState !== 'live') throw Error('No live video track.')
    const input = track
    const ws = socket = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws/camera/`)
    const id = crypto.randomUUID()
    await new Promise<void>((resolve, reject) => {
      let answered = false
      const timer = setTimeout(() => fail('Camera negotiation timed out. Check TURN.'), 25000)
      life.signal.addEventListener('abort', () => {
        clearTimeout(timer)
        reject(life.signal.reason)
      }, { once: true })

      function fail(message: string) {
        if (life.signal.aborted) return
        if (!answered) reject(Error(message))
        release()
        if (answered) onError(message)
      }

      input.onended = () => fail('Video source ended.')
      video.onended = () => fail('Local clip ended.')
      ws.onopen = () => ws.send(JSON.stringify({ token }))
      ws.onclose = () => fail('Camera disconnected.')
      ws.onerror = () => fail('Camera socket failed.')
      ws.onmessage = async event => {
        if (life.signal.aborted) return
        try {
          const message = JSON.parse(event.data)
          if (message.type === 'ready' && !peer) {
            const pc = peer = new RTCPeerConnection(message.rtc_configuration)
            pc.onconnectionstatechange = () => {
              if (pc.connectionState === 'failed') fail('ICE failed. Check the TURN service.')
            }
            pc.addTransceiver(input, { direction: 'sendonly' })
            await pc.setLocalDescription(await pc.createOffer())
            await waitForIce(pc, life.signal)
            if (pc.getConfiguration().iceTransportPolicy === 'relay'
                && !pc.localDescription?.sdp.includes(' typ relay')) {
              throw Error('No relay candidate. Check the TURN service.')
            }
            ws.send(JSON.stringify({ type: 'offer', request_id: id, sdp: pc.localDescription?.sdp }))
          } else if (message.type === 'answer' && message.request_id === id && peer) {
            await peer.setRemoteDescription({ type: 'answer', sdp: message.sdp })
            answered = true
            clearTimeout(timer)
            resolve()
          } else if (message.type === 'error') {
            fail(message.message)
          }
        } catch (error) {
          fail(String(error))
        }
      }
    })
  } catch (error) {
    if (!life.signal.aborted) release()
    throw error
  }
}

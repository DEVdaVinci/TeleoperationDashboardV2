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

const cameraErrors: Record<string, string> = {
  NotAllowedError: 'Camera access denied. Allow camera access for this site and retry.',
  NotFoundError: 'No webcam detected. Check the selected input in browser settings.',
  NotReadableError: 'Camera unavailable. Close other apps using it, then reconnect.',
  AbortError: 'Camera startup interrupted. Check the camera and reconnect.',
  OverconstrainedError: 'Camera cannot deliver the requested video format.',
  SecurityError: 'Camera disabled by browser settings. Use localhost and check permissions.',
}

/** A previous tab can still be releasing the device when the operator reconnects. */
async function openCamera(signal: AbortSignal) {
  if (!navigator.mediaDevices?.getUserMedia) throw Error('Use localhost for camera access.')
  for (let attempt = 0; attempt < 2; attempt++) {
    signal.throwIfAborted()
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: false,
        video: { width: { ideal: 960 }, height: { ideal: 540 }, frameRate: { ideal: 20, max: 30 } },
      })
      const track = stream.getVideoTracks()[0]
      if (!signal.aborted && track?.readyState === 'live') return { stream, track }
      stream.getTracks().forEach(t => t.stop())
      signal.throwIfAborted()
    } catch (error) {
      signal.throwIfAborted()
      if (!(error instanceof DOMException)) throw error
      const transient = error.name === 'NotReadableError' || error.name === 'AbortError'
      if (attempt || !transient) throw Error(cameraErrors[error.name] ?? 'Unable to open camera.')
    }
    if (!attempt) await new Promise(resolve => setTimeout(resolve, 600))
  }
  throw Error('Camera closed during startup. Check the input and close competing camera apps.')
}

/** Send the original track. Mirroring belongs on the preview element only. */
export async function capture(
  source: 'webcam' | File, token: string, video: HTMLVideoElement,
  signal: AbortSignal, onError: (message: string) => void,
): Promise<void> {
  signal.throwIfAborted()
  const life = new AbortController()
  let socket: WebSocket | undefined
  let peer: RTCPeerConnection | undefined
  let url: string | undefined
  let input: MediaStreamTrack | undefined
  let timeout: number | undefined
  let muteTimer: number | undefined
  video.muted = true
  video.playsInline = true

  function release() {
    signal.removeEventListener('abort', release)
    life.abort()
    clearTimeout(timeout)
    clearTimeout(muteTimer)
    socket?.close()
    peer?.close()
    input?.stop()
    video.onended = null
    video.pause()
    video.srcObject = null
    video.removeAttribute('src')
    video.load()
    if (url) URL.revokeObjectURL(url)
  }
  signal.addEventListener('abort', release, { once: true })

  try {
    if (source === 'webcam') {
      const startup = new Promise<never>((_, reject) => {
        timeout = window.setTimeout(
          () => reject(Error('Webcam startup timed out. Check the camera permission prompt.')), 45000)
      })
      const camera = await Promise.race([openCamera(life.signal), startup])
      if (life.signal.aborted) {
        camera.track.stop()
        life.signal.throwIfAborted()
      }
      input = camera.track
      video.srcObject = camera.stream
      await Promise.race([video.play(), startup])
      clearTimeout(timeout)
      life.signal.throwIfAborted()
      if (input.readyState !== 'live') throw Error('Webcam stopped before negotiation. Reconnect.')
    } else if (!('captureStream' in video)) {
      throw Error('Local clips require Chrome or Edge.')
    }

    const ws = socket = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws/camera/`)
    const id = crypto.randomUUID()
    await new Promise<void>((resolve, reject) => {
      let streaming = false
      life.signal.addEventListener('abort', () => reject(life.signal.reason), { once: true })

      function fail(message: string) {
        if (life.signal.aborted) return
        if (!streaming) reject(Error(message))
        release()
        if (streaming) onError(message)
      }

      function deadline(message: string, ms: number) {
        clearTimeout(timeout)
        timeout = window.setTimeout(() => fail(message), ms)
      }

      function monitor(track: MediaStreamTrack) {
        track.onended = () => fail(source === 'webcam'
          ? 'Webcam stopped. Check camera access and reconnect.' : 'Local clip ended.')
        track.onmute = () => {
          clearTimeout(muteTimer)
          muteTimer = window.setTimeout(() => fail('Video track stayed muted. Reconnect the source.'), 3500)
        }
        track.onunmute = () => clearTimeout(muteTimer)
      }

      if (input) monitor(input)
      deadline('Camera signaling timed out. Reconnect to the station.', 10000)
      ws.onopen = () => ws.send(JSON.stringify({ token }))
      ws.onclose = event => fail(event.code === 4403
        ? 'Camera session expired. Disconnect and reconnect.' : 'Camera socket closed.')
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
            const sender = pc.addTransceiver(input ?? 'video', { direction: 'sendonly' }).sender
            deadline('Relay gathering timed out. Check the TURN service.', 15000)
            await pc.setLocalDescription(await pc.createOffer())
            await waitForIce(pc, life.signal)
            if (pc.getConfiguration().iceTransportPolicy === 'relay'
                && !pc.localDescription?.sdp.includes(' typ relay')) {
              throw Error('No relay candidate. Check the TURN service.')
            }
            deadline('No camera answer. Check the station and reconnect.', 22000)
            ws.send(JSON.stringify({ type: 'offer', request_id: id, sdp: pc.localDescription?.sdp }))
            if (source !== 'webcam') {
              // Delay playback until signaling has a complete offer, keeping short clips usable.
              video.src = url = URL.createObjectURL(source)
              video.onended = () => fail('Local clip ended.')
              await video.play()
              life.signal.throwIfAborted()
              input = (video as ClipVideo).captureStream().getVideoTracks()[0]
              if (!input || input.readyState !== 'live') throw Error('Clip has no playable video track.')
              monitor(input)
              await sender.replaceTrack(input)
            }
          } else if (message.type === 'answer' && message.request_id === id && peer) {
            await peer.setRemoteDescription({ type: 'answer', sdp: message.sdp })
            if (life.signal.aborted || streaming) return
            deadline('No decoded video after negotiation. Check the camera and TURN.', 22000)
          } else if (message.type === 'stats' && message.decoded_frames > 0 && !streaming) {
            streaming = true
            clearTimeout(timeout)
            resolve()
          } else if (message.type === 'error') {
            fail(message.message)
          }
        } catch (error) {
          fail(error instanceof DOMException ? `Camera negotiation failed (${error.name}). Reconnect.` :
            error instanceof Error ? error.message : 'Camera setup failed.')
        }
      }
    })
  } catch (error) {
    if (!life.signal.aborted) release()
    throw error
  }
}

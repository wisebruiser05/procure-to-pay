// speech.js - the microphone on the Ask page, the page's only JavaScript.
//   press 🎤, speak, press ■ (recording stops by itself after 60 seconds)
//   the recording goes to POST /ask/transcribe (Whisper on Groq) with the form's CSRF token
//   the text lands in the question box: the person checks it, fixes it if needed, and presses Ask
// Nothing is sent to the agent here. Without a microphone, or in a browser that cannot record, the button
// stays hidden and the page works exactly as before.
(() => {
  const LONGEST_SECONDS = 60
  const button = document.querySelector('[data-speech]')
  const box = document.getElementById('question')
  const status = document.querySelector('.speech-status')
  const form = button && button.closest('form')
  if (!button || !box || !status || !form || box.disabled) return
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia || !window.MediaRecorder) return
  button.hidden = false

  let recorder = null
  let pieces = []
  let ticking = null
  const say = (text, problem = false) => { status.textContent = text; status.classList.toggle('problem', problem) }
  const clock = seconds => `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`
  const showListening = listening => {
    button.classList.toggle('recording', listening)
    button.textContent = listening ? '■' : '🎤'
    button.setAttribute('aria-label', listening ? 'Stop recording' : 'Speak your question')
    button.title = button.getAttribute('aria-label')
  }

  async function start () {
    let microphone
    try {
      microphone = await navigator.mediaDevices.getUserMedia({ audio: true })
    } catch {
      say('The microphone is blocked. Allow it for this page (the icon in the address bar), or type your question.', true)
      return
    }
    pieces = []
    recorder = new MediaRecorder(microphone)
    recorder.ondataavailable = event => { if (event.data.size) pieces.push(event.data) }
    recorder.onstop = () => { microphone.getTracks().forEach(track => track.stop()); writeOut() }
    recorder.start()
    showListening(true)
    let seconds = 0
    say(`Listening… ${clock(0)}. Press ■ when you are done.`)
    ticking = setInterval(() => {
      seconds += 1
      say(`Listening… ${clock(seconds)}. Press ■ when you are done.`)
      if (seconds >= LONGEST_SECONDS) stop()
    }, 1000)
  }

  function stop () {
    clearInterval(ticking)
    showListening(false)
    if (recorder && recorder.state !== 'inactive') recorder.stop()
  }

  async function writeOut () {
    const type = recorder.mimeType || 'audio/webm'
    const ending = type.includes('mp4') ? 'mp4' : type.includes('ogg') ? 'ogg' : 'webm'
    const sent = new FormData()
    sent.append('csrf', form.querySelector('input[name="csrf"]').value)
    sent.append('audio', new Blob(pieces, { type }), `question.${ending}`)
    button.disabled = true
    say('Writing out your question…')
    try {
      const answer = await fetch('/ask/transcribe', { method: 'POST', body: sent, credentials: 'same-origin' })
      const result = await answer.json().catch(() => ({}))
      if (answer.ok && result.text) {
        const joined = box.value.trim() ? `${box.value.trim()} ${result.text}` : result.text
        box.value = joined.slice(0, box.maxLength > 0 ? box.maxLength : joined.length)
        box.focus()
        say('Check the text, fix it if needed, then press Ask.')
      } else {
        say(result.error || 'Your question could not be written out. Please type it.', true)
      }
    } catch {
      say('The page could not be reached. Please type your question.', true)
    } finally {
      button.disabled = false
    }
  }

  button.addEventListener('click', () => (recorder && recorder.state === 'recording' ? stop() : start()))
})()

// Normalize the browser recorder's WebM/MP4/Ogg to interoperable mono 16kHz PCM16 WAV.
// Called only after explicit upload consent. Audio never leaves the page before this operation.
export async function toPcmWave(input: Blob): Promise<Blob> {
  if (input.size > 10*1024*1024) throw new Error('录音文件过大，请缩短录音。')
  const ctx = new AudioContext()
  let decoded: AudioBuffer
  try { decoded = await ctx.decodeAudioData(await input.arrayBuffer()) }
  finally { await ctx.close() }
  if (!Number.isFinite(decoded.duration) || decoded.duration <= 0 || decoded.duration > 120)
    throw new Error('每段录音最多 120 秒，请缩短后再试。')
  const rate=16000
  const off=new OfflineAudioContext(1,Math.ceil(decoded.duration*rate),rate)
  const source=off.createBufferSource();source.buffer=decoded;source.connect(off.destination);source.start()
  const pcm=(await off.startRendering()).getChannelData(0)
  const bytes=new ArrayBuffer(44+2*pcm.length), v=new DataView(bytes)
  function tag(offset:number,str:string){for(let i=0;i<str.length;i++)v.setUint8(offset+i,str.charCodeAt(i))}
  tag(0,'RIFF');v.setUint32(4,36+2*pcm.length,true);tag(8,'WAVE');tag(12,'fmt ');v.setUint32(16,16,true)
  v.setUint16(20,1,true);v.setUint16(22,1,true);v.setUint32(24,rate,true);v.setUint32(28,2*rate,true)
  v.setUint16(32,2,true);v.setUint16(34,16,true);tag(36,'data');v.setUint32(40,2*pcm.length,true)
  for(let i=0;i<pcm.length;i++){const x=Math.max(-1,Math.min(1,pcm[i]!));v.setInt16(44+2*i,Math.round(x*(x<0?32768:32767)),true)}
  return new Blob([bytes],{type:'audio/wav'})
}

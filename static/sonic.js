(() => {
    let source, ready, capture, job, looking, stopped, activeTrack;
    const profile=()=>document.body.dataset.profile;
    const saved=new Map();
    const cacheKey=()=>profile()+"|"+currentTrack?.video_id;
    const text=message=>{
        const target=document.getElementById("sound-note");
        if (target) target.textContent=message;
    };
    // Keep an instrumental intro from outweighing a later verse. Old single
    // window results are refreshed lazily when the track actually plays.
    function combine(old, part, start){
        const samples=[...(old?.offsets||[]),Math.floor(start)];
        const n=samples.length;
        const mean=(a,b)=>a+(b-a)/n;
        const peak=indices=>Math.max(...indices.map(i=>part.tags[i]));
        const singing=peak([13,15,17,18,19,20,26,27,33,35,36,39,40,48,49]);
        const absent=peak([21,28,44]);
        const positive=singing>=.13 && singing>absent*1.1;
        const strong=singing>=.23 && singing>absent*1.3;
        const hits=(old?.hits||0)+Number(positive);
        const instrumental=(old?.instrumental||0)+Number(absent>=.31 && singing<.075);
        let voice="unknown";
        if(strong || old?.voice==="present" || hits>=2) voice="present";
        else if(n>=3 && instrumental===n && Math.max(...samples)-Math.min(...samples)>=30) voice="absent";
        const tags=part.tags.map((v,i)=>old?mean(old.tags[i],v):v);
        return {...part,offsets:samples,hits,instrumental,voice,tags,
                bass:old?mean(old.bass,part.bass):part.bass,
                energy:old?mean(old.energy,part.energy):part.energy,
                bpm:part.bpm||old?.bpm||0};
    }
    function describe(f) {
        const tags=f.tags;
        const instruments={0:"гитара",4:"струнные",5:"ударные",9:"фортепиано",12:"скрипка",14:"синтезатор",25:"флейта",43:"виолончель"};
        const parts=[f.bpm?"≈ "+f.bpm+" BPM":"",f.bass>.43?"глубокий бас":f.bass<.16?"лёгкий бас":"умеренный бас",
                     f.energy>.73?"энергично":f.energy<.45?"спокойно":"средняя энергия"];
        if(f.voice==="present") parts.push("вокал");
        else if(f.voice==="absent") parts.push("вокал не обнаружен во фрагментах");
        else if(f.offsets.length<3 && audio.duration>audio.currentTime+16) parts.push("уточняем вокал…");
        for (const i of Object.keys(instruments).filter(i=>tags[i]>.18).sort((a,b)=>tags[b]-tags[a]).slice(0,2)) parts.push(instruments[i]);
        return parts.filter(Boolean).join(" · ");
    }
    function stopCapture() {
        if(!capture) return;
        capture.port.onmessage=null;
        capture.port.postMessage("stop");
        try { source.disconnect(capture); } catch {}
        capture=null;
    }
    window.meloraSoundSource=node=>{ source=node; };
    window.meloraSoundInfo=()=>{
        const f=saved.get(cacheKey());
        if(f) text(describe(f));
        else if(job?.key===cacheKey()) text("Musicnn анализирует фрагмент…");
        else if(stopped===cacheKey()) text("Нет оценки для этого фрагмента");
        else text("Анализ во время воспроизведения");
    };
    function analyze(samples,track,id,key,start,rate=beatContext.sampleRate) {
        const worker=new Worker("/static/sonic-worker.js");
        job={worker,key};
        const timeout=setTimeout(()=>finish(null),20000);
        async function finish(f){
            clearTimeout(timeout);
            worker.terminate();
            if (job?.worker!==worker) return;
            job=null;
            if(id!==profile()) return;
            if(!f) {stopped=key;window.meloraSoundInfo();return;}
            f=combine(saved.get(key),f,start);
            saved.set(key,f);
            if(saved.size>120) saved.delete(saved.keys().next().value);
            window.meloraSoundInfo();
            const {video_id,artist,title,duration,thumbnail}=track;
            try {
                await requestJson("/api/sonic",{method:"POST",
                    headers:{"Content-Type":"application/json","X-Melora-Profile":id},
                    body:JSON.stringify({track:{video_id,artist,title,duration:duration||"",thumbnail:thumbnail||""},...f})});
            } catch {
                saved.delete(key);
                stopped=key;
                if(cacheKey()===key) text("Не удалось сохранить анализ");
            }
        }
        worker.onmessage=e=>finish(e.data);
        worker.onerror=()=>finish(null);
        worker.postMessage({samples,rate},[samples.buffer]);
    }

    // WKWebView must keep its native audio route. Decode a read-only sample
    // off the output graph and feed the same worker as the desktop player.
    let mobileSample, decoded;
    function discardSample(){
        mobileSample?.abort();
        mobileSample=null;
        decoded=null;
    }
    audio.addEventListener("emptied",discardSample);
    async function hlsSample(response,start,signal){
        const text=await response.text();
        if(/#EXT-X-(KEY|BYTERANGE|STREAM-INF|DISCONTINUITY)/.test(text)) return null;
        const refs=[];
        const init=text.match(/^#EXT-X-MAP:URI="(\/api\/soundcloud\/hls\/part\/[\w-]+)/m);
        if(init) refs.push(init[1]);
        let at=0,base;
        for(const row of text.matchAll(/#EXTINF:([\d.]+),[^\n]*\n(\/api\/soundcloud\/hls\/part\/[\w-]+)/g)){
            const end=at+Number(row[1]);
            if(end>start){
                base??=at;
                refs.push(row[2]);
                if(end>=start+12 || refs.length>=4) break;
            }
            at=end;
        }
        if(base==null) return null;
        const parts=[];
        let size=0;
        for(const ref of refs){
            const part=await fetch(ref,{signal});
            if(!part.ok) return null;
            const bytes=await part.arrayBuffer();
            if((size+=bytes.byteLength)>2*1024*1024) return null;
            parts.push(bytes);
        }
        return {bytes:await new Blob(parts).arrayBuffer(),offset:start-base};
    }
    async function readSample(url,start,signal){
        if(decoded?.url===url) return {buffer:decoded.buffer,offset:start};
        if(url.startsWith("blob:")){
            const file=await (await fetch(url,{signal})).blob();
            if(file.size>16*1024*1024 || audio.duration>420) return null;
            return {bytes:await file.arrayBuffer(),offset:start,cache:true};
        }
        const resource=new URL(url,location.href);
        if(resource.origin!==location.origin || !resource.pathname.startsWith("/api/")) return null;
        const range=(from,to)=>fetch(url,{signal,headers:{Range:"bytes="+from+"-"+to}});
        const head=await range(0,1);
        if(/mpegurl/i.test(head.headers.get("content-type"))) return hlsSample(head,start,signal);
        const size=Number(head.headers.get("content-range")?.split("/")[1]);
        head.body?.cancel().catch(()=>{});
        // A remuxed MP4 needs its sample tables. Decode once, under the
        // same duration and size limits as next-track preloading.
        if(head.status===206 && size>0 && size<=10*1024*1024 && audio.duration<=420 &&
                head.headers.get("content-type")?.startsWith("audio/mp4") && !navigator.connection?.saveData) {
            const file=await range(0,size-1);
            if(file.status!==206 || Number(file.headers.get("content-length"))!==size){
                file.body?.cancel().catch(()=>{});
                return null;
            }
            return {bytes:await file.arrayBuffer(),offset:start,cache:true};
        }
        if(head.status!==206 || !size || !/audio\/(mpeg|mp3)/i.test(head.headers.get("content-type"))) return null;
        const perSecond=size/audio.duration;
        const from=Math.floor(Math.max(0,start-2)*perSecond);
        const part=await range(from,Math.min(size-1,from+Math.ceil(perSecond*15),from+1024*1024-1));
        if(part.status!==206 || !part.headers.get("content-range")?.startsWith("bytes "+from+"-")){
            part.body?.cancel().catch(()=>{});
            return null;
        }
        return {bytes:await part.arrayBuffer(),offset:start-from/perSecond};
    }
    async function analyzeNative(track,id,key){
        const url=audio.currentSrc || audio.src;
        const start=audio.currentTime;
        const controller=mobileSample=new AbortController();
        const signal=AbortSignal.any([controller.signal,AbortSignal.timeout(12000)]);
        const valid=()=>!signal.aborted && mobileSample===controller && id===profile() &&
            currentTrack===track && (audio.currentSrc || audio.src)===url;
        try {
            const part=await readSample(url,start,signal);
            if(!valid()) return;
            if(!part) {stopped=key;return;}
            const buffer=part.buffer || await new OfflineAudioContext(1,1,16000).decodeAudioData(part.bytes);
            if(!valid()) return;
            if(part.cache) decoded={url,buffer};
            const offset=Math.floor(part.offset*buffer.sampleRate);
            const n=Math.min(12*buffer.sampleRate,buffer.length-offset);
            if(n<5*buffer.sampleRate) {stopped=key;return;}
            const mono=new Float32Array(n);
            for(let c=0;c<buffer.numberOfChannels;c++){
                const channel=buffer.getChannelData(c);
                for(let i=0;i<n;i++) mono[i]+=channel[offset+i]/buffer.numberOfChannels;
            }
            analyze(mono,track,id,key,start,buffer.sampleRate);
        } catch {
            if(mobileSample===controller) stopped=key;
        } finally {
            if(mobileSample===controller) mobileSample=null;
            window.meloraSoundInfo();
        }
    }
    async function listen(){
        const track=currentTrack,id=profile(),key=cacheKey();
        if(!id||!track||audio.paused||audio.seeking||audio.currentTime<2||audio.readyState<3||
            stopped===key||job||capture||looking||volumeLevel===0||audio.muted) return;
        const offsets=saved.get(key)?.offsets||[];
        const duration=Number.isFinite(audio.duration)?audio.duration:200;
        const slots=[2,Math.min(25,duration*.20),Math.min(54,duration*.42),Math.min(105,duration*.68)];
        if(offsets.length>=4 || audio.currentTime<slots[offsets.length] ||
            offsets.some(t=>Math.abs(audio.currentTime-t)<12) || duration-audio.currentTime<6) return;
        looking=true;
        try {
            if(activeTrack!==key && !saved.has(key)) {
                const data=await requestJson("/api/sonic?id="+encodeURIComponent(track.video_id),
                    {headers:{"X-Melora-Profile":id}});
                activeTrack=key;
                if(data.features?.offsets?.length) {
                    saved.set(key,data.features);
                    if(saved.size>120) saved.delete(saved.keys().next().value);
                    window.meloraSoundInfo();
                    return;
                }
            }
            if(track!==currentTrack||profile()!==id||audio.paused||audio.seeking) return;
            if(!source){
                if(nativeHls && Number.isFinite(audio.duration) && window.OfflineAudioContext &&
                        (!navigator.connection?.saveData || localStream))
                    await analyzeNative(track,id,key);
                return;
            }
            ready??=beatContext.audioWorklet.addModule("/static/sonic-input.js");
            await ready;
            if(currentTrack!==track||id!==profile()||audio.paused||audio.seeking||audio.readyState<3) return;
            const start=audio.currentTime;
            const seconds=Math.min(12,Math.floor(audio.duration-start-1)||12);
            if(seconds<5) return;
            const node=new AudioWorkletNode(beatContext,"sonic-input",{
                numberOfInputs:1, numberOfOutputs:0, processorOptions:{seconds}
            });
            capture=node;
            node.port.onmessage=e=>{
                if(capture!==node) return;
                stopCapture();
                if(track===currentTrack&&profile()===id) {
                    try {analyze(e.data,track,id,key,start);} catch {stopped=key;}
                    window.meloraSoundInfo();
                }
            };
            source.connect(node);
        } catch {stopCapture();stopped=key;window.meloraSoundInfo();}
        finally {looking=false;}
    }
    for(const event of ["seeking","waiting","pause","emptied","ended","error"]) audio.addEventListener(event,stopCapture);
    audio.addEventListener("timeupdate",listen);
    audio.addEventListener("playing",listen);
})();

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
    function analyze(samples,track,id,key,start) {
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
        worker.postMessage({samples,rate:beatContext.sampleRate},[samples.buffer]);
    }
    async function listen(){
        const track=currentTrack,id=profile(),key=cacheKey();
        if(!id||!source||!track||audio.paused||audio.seeking||audio.currentTime<2||audio.readyState<3||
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

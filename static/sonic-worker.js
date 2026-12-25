// One local worker per uncached track. MTT_musicnn 0.1.0, see vendor/musicnn-LICENSE.txt.
"use strict";
const F = Float32Array;
const clip = x => Math.max(0, Math.min(1,x));

function resample(samples, rate) {
    if (rate === 16000) return samples;
    const step = rate / 16000, out = new F(Math.floor(samples.length / step));
    // Windowed sinc, precomputed sub-sample phases to suppress aliasing.
    const phases = Array.from({length:64},(_,i)=>{
        const taps = new F(32);
        let sum = 0;
        for (let j=0;j<32;j++) {
            const x=j-15-i/64, a=Math.PI*x*0.94/step;
            sum += taps[j]=(a ? Math.sin(a)/a : 1)*(.5+.5*Math.cos(Math.PI*x/16));
        }
        return taps.map(v=>v/sum);
    });
    for (let n=0;n<out.length;n++) {
        const pos=n*step, base=Math.floor(pos), taps=phases[Math.floor((pos-base)*64)];
        let value=0;
        for (let j=0;j<32;j++) value+=(samples[base+j-15]||0)*taps[j];
        out[n]=value;
    }
    return out;
}

function spectrum(samples) {
    const cos=new F(512), sin=new F(512), rev=new Uint16Array(512);
    for(let i=0;i<512;i++){
        cos[i]=Math.cos(2*Math.PI*i/512);
        sin[i]=-Math.sin(2*Math.PI*i/512);
        for(let j=0;j<9;j++) rev[i]=(rev[i]<<1)|((i>>j)&1);
    }
    const maxMel=15+Math.log(8)*27/Math.log(6.4);
    const edges=Array.from({length:98},(_,i)=>{
        const m=i*maxMel/97;
        return m<15 ? m*200/3 : 1000*Math.pow(6.4,(m-15)/27);
    });
    const filters=Array.from({length:96},(_,i)=>{
        const [a,b,c]=edges.slice(i,i+3), list=[];
        for(let k=Math.ceil(a/31.25);k<=c/31.25;k++){
            const f=k*31.25;
            list.push([k,2*Math.min((f-a)/(b-a),(c-f)/(c-b))/(c-a)]);
        }
        return list;
    });
    const re=new F(512), im=new F(512), frames=Math.floor((samples.length-512)/256)+1;
    const mel=new F(frames*96), flux=new F(frames);
    let low=0, total=0, rms=0;
    for(const x of samples) rms+=x*x;
    if(rms/samples.length<1e-8) return null;
    for(let t=0;t<frames;t++){
        for(let i=0;i<512;i++) re[rev[i]]=samples[t*256+i]*(.5-.5*cos[i]);
        im.fill(0);
        for(let size=2;size<=512;size*=2){
            for(let i=0;i<512;i+=size) for(let j=0;j<size/2;j++){
                const k=j*512/size, a=i+j, b=a+size/2;
                const x=re[b]*cos[k]-im[b]*sin[k], y=re[b]*sin[k]+im[b]*cos[k];
                re[b]=re[a]-x; im[b]=im[a]-y; re[a]+=x; im[a]+=y;
            }
        }
        for(let k=0;k<=256;k++){
            re[k]=re[k]**2+im[k]**2;
            if(k>0) { total+=re[k]; if(k<=5) low+=re[k]; }
        }
        for(let i=0;i<96;i++){
            let power=0;
            for(const [bin,w] of filters[i]) power+=re[bin]*w;
            const idx=t*96+i;
            mel[idx]=Math.log10(1+10000*power);
            if(t) flux[t]+=Math.max(0,mel[idx]-mel[idx-96]);
        }
    }
    // Autocorrelation of log-mel onsets. Weak peaks produce no BPM estimate.
    const avg=flux.reduce((a,b)=>a+b)/frames;
    const onsets=flux.map(x=>Math.max(0,x-avg));
    const corr=lag=>{
        let xy=0,xx=0,yy=0;
        for(let i=lag;i<frames;i++) {
            const a=onsets[i], b=onsets[i-lag];
            xy+=a*b; xx+=a*a; yy+=b*b;
        }
        return xy/Math.sqrt(xx*yy+1e-10);
    };
    let peak=0,bpm=0;
    for(let lag=20;lag<=58;lag++){
        const score=corr(lag)+.42*corr(2*lag)+.23*corr(3*lag);
        if(score>peak){peak=score;bpm=Math.round(3750/lag);}
    }
    const energy=clip((Math.log10(rms/samples.length)+4)/3.3*.72+Math.min(1,avg/18)*.28);
    return {mel,frames,bpm:peak>.38?bpm:0,bass:clip(low/total),energy};
}

// Channels-last convolution, batch normalization after ReLU, then frequency max.
function infer(patch,weights) {
    let cursor=0;
    const take=n=>weights.subarray(cursor,cursor+=n);
    function bn(n){
        const gamma=take(n), beta=take(n), mean=take(n), variance=take(n);
        const scale=gamma.map((g,i)=>g/Math.sqrt(variance[i]+.001));
        const bias=beta.map((v,i)=>v-mean[i]*scale[i]);
        return (v,k)=>v*scale[k]+bias[k];
    }
    const normalize=bn(1);
    const input=patch.map(v=>normalize(v,0));
    const T=187;
    function conv(x,width,h,w,n,skip=false) {
        const kernel=take(h*w*n), bias=take(n), norm=bn(n);
        const out=new F(T*n).fill(-Infinity), sums=new F(n);
        for(let t=0;t<T;t++) {
            const start=t-Math.floor((h-1)/2);
            for(let col=0;col<=width-w;col++){
                sums.set(bias);
                for(let row=Math.max(0,-start);row<Math.min(h,T-start);row++){
                    let p=(start+row)*width+col, offset=row*w*n;
                    for(let k=0;k<w;k++,p++,offset+=n) {
                        const v=x[p];
                        for(let f=0;f<n;f++) sums[f]+=v*kernel[offset+f];
                    }
                }
                for(let f=0;f<n;f++){
                    const idx=t*n+f;
                    out[idx]=Math.max(out[idx],norm(Math.max(0,sums[f]),f)+(skip?x[idx]:0));
                }
            }
        }
        return out;
    }
    function join(layers,n){
        const result=new F(T*n);
        for(let t=0;t<T;t++){
            let offset=t*n;
            for(const layer of layers){
                const width=layer.length/T;
                result.set(layer.subarray(t*width,(t+1)*width),offset);
                offset+=width;
            }
        }
        return result;
    }
    const front=join([conv(input,96,7,38,204),conv(input,96,7,67,204),
        ...[128,64,32].map(h=>conv(input,96,h,1,51))],561);
    const first=conv(front,561,7,561,64), second=conv(first,64,7,64,64,true);
    const third=conv(second,64,7,64,64,true), mid=join([front,first,second,third],753);
    const pool=new F(1506), standard=bn(1506);
    // MTT concatenates max and mean on axis 2 before flattening [753,2].
    // Each normalization coefficient expects adjacent max/mean for one filter.
    for(let i=0;i<753;i++) pool[2*i]=-Infinity;
    for(let i=0;i<mid.length;i++){
        const j=(i%753)*2;
        pool[j]=Math.max(pool[j],mid[i]);
        pool[j+1]+=mid[i]/T;
    }
    function dense(x,n,last){
        const kernel=take(n*x.length), bias=take(n), transform=last?null:bn(n);
        return bias.map((v,j)=>{
            for(let i=0;i<x.length;i++) v+=x[i]*kernel[i*n+j];
            return last?1/(1+Math.exp(-v)):transform(Math.max(v,0),j);
        });
    }
    const tags=dense(dense(pool.map(standard),200,false),50,true);
    if(cursor!==weights.length || !tags.every(Number.isFinite)) throw Error("Invalid network");
    return Array.from(tags,v=>Math.round(v*10000)/10000);
}
self.onmessage=async({data})=>{
    try {
        const values=spectrum(resample(data.samples,data.rate));
        if(!values || values.frames<187) return self.postMessage(null);
        const {mel,frames,bpm,bass,energy}=values;
        const weights=new F(await (await fetch("/static/vendor/mtt-musicnn.bin")).arrayBuffer());
        const start=Math.floor((frames-187)/2)*96;
        const tags=infer(mel.subarray(start,start+187*96),weights);
        self.postMessage({bpm,bass,energy,tags});
    } catch { self.postMessage(null); }
};


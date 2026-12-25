// Passive tap on the existing media source. No microphone or output channel.
class SonicInput extends AudioWorkletProcessor {
    constructor(options) {
        super();
        this.samples=new Float32Array(Math.round(sampleRate*options.processorOptions.seconds));
        this.cursor=0;
        this.port.onmessage=()=>{this.samples=null;};
    }
    process(inputs) {
        if(!this.samples) return false;
        const channels=inputs[0];
        if(!channels?.length) return true;
        const a=channels[0], b=channels[1]||a;
        for(let i=0;i<a.length && this.cursor<this.samples.length;i++){
            this.samples[this.cursor++]=(a[i]+b[i])*.5;
        }
        if(this.cursor===this.samples.length) {
            this.port.postMessage(this.samples,[this.samples.buffer]);
            this.samples=null;
            return false;
        }
        return true;
    }
}
registerProcessor("sonic-input",SonicInput);

import groovy.json.JsonOutput
import org.jlab.groot.data.GraphErrors
import org.jlab.groot.fitter.DataFitter
import org.jlab.groot.math.F1D
import org.jlab.detector.pulse.ModeAHDC
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicReference

// Independent cross-module boundary checks. No production source is modified.
class ReviewGateFunction extends F1D {
    final CountDownLatch entered
    final CountDownLatch release
    final AtomicBoolean first=new AtomicBoolean(true)
    ReviewGateFunction(String name,CountDownLatch entered,CountDownLatch release) {
        super(name,'[level]',-0.5d,12d);this.entered=entered;this.release=release;setParameter(0,1d)
    }
    @Override double evaluate(double x) {
        if(first.compareAndSet(true,false)) {
            entered.countDown()
            if(release!=null && !release.await(10L,TimeUnit.SECONDS)) throw new IllegalStateException('Fixture gate timeout')
        }
        super.evaluate(x)
    }
}
class ReviewThrowFunction extends F1D {
    ReviewThrowFunction(){super('intentional_failure','[level]',-0.5d,12d);setParameter(0,1d)}
    @Override double evaluate(double x){throw new IllegalArgumentException('intentional review fixture failure')}
}
def graph={String name->
    def g=new GraphErrors(name)
    for(int i=0;i<12;i++)g.addPoint(i,3d,0d,1d)
    g
}
List<Map> checks=[]
PrintStream savedOut=System.out,savedErr=System.err
CountDownLatch inside=new CountDownLatch(2),release=new CountDownLatch(1),quietCalled=new CountDownLatch(1),quietInside=new CountDownLatch(1)
def a=new ReviewGateFunction('ordinary_a',inside,release)
def b=new ReviewGateFunction('ordinary_b',inside,release)
def q=new ReviewGateFunction('quiet',quietInside,null)
AtomicReference<Throwable> failure=new AtomicReference<>()
Thread ta=new Thread({try{DataFitter.fit(a,graph('a'),'')}catch(Throwable e){failure.compareAndSet(null,e)}} as Runnable,'review-ordinary-a')
Thread tb=new Thread({try{DataFitter.fit(b,graph('b'),'')}catch(Throwable e){failure.compareAndSet(null,e)}} as Runnable,'review-ordinary-b')
Thread tq=new Thread({try{quietCalled.countDown();DataFitter.fit(q,graph('q'),'Q')}catch(Throwable e){failure.compareAndSet(null,e)}} as Runnable,'review-quiet')
[ta,tb,tq].each{it.setDaemon(true)}
boolean bothActive=false,quietQueued=false,streamsBeforeRelease=false
try {
    ta.start();tb.start()
    bothActive=inside.await(5L,TimeUnit.SECONDS)
    tq.start();quietCalled.await(5L,TimeUnit.SECONDS)
    long deadline=System.nanoTime()+2_000_000_000L
    while(tq.state!=Thread.State.WAITING && tq.isAlive() && System.nanoTime()<deadline) Thread.onSpinWait()
    quietQueued=tq.state==Thread.State.WAITING && quietInside.count==1
    streamsBeforeRelease=System.out.is(savedOut)&&System.err.is(savedErr)
} finally {release.countDown()}
[ta,tb,tq].each{it.join(10000L)}
boolean finished=[ta,tb,tq].every{!it.isAlive()}
boolean restored=System.out.is(savedOut)&&System.err.is(savedErr)
checks.add([id:'MIXED_Q_NONQ_LOCK',pass:bothActive&&quietQueued&&streamsBeforeRelease&&finished&&restored&&failure.get()==null&&[a,b,q].every{it.isFitValid()},
    two_ordinary_fits_simultaneously_in_objective:bothActive,quiet_waited_before_objective:quietQueued,
    streams_unredirected_while_ordinary_fits_active:streamsBeforeRelease,finished:finished,streams_restored:restored,
    values:[a,b,q].collect{it.getParameter(0)},error:failure.get()?.toString()])

def broken=new ReviewThrowFunction();broken.setFitValid(true)
DataFitter.fit(broken,graph('exception'),'Q')
checks.add([id:'Q_EXCEPTION_RESTORATION',pass:!broken.isFitValid()&&System.out.is(savedOut)&&System.err.is(savedErr),
    validity:broken.isFitValid(),stdout_restored:System.out.is(savedOut),stderr_restored:System.err.is(savedErr)])

def fixed=new F1D('bounded_fixed','[offset]+[slope]*x',-0.5d,12d)
fixed.setParameters([0.5d,1d] as double[]);fixed.setParLimits(0,0d,1d);fixed.setParStep(0,0d)
def line=new GraphErrors('line')
for(int i=0;i<12;i++)line.addPoint(i,0.5d+2d*i,0d,1d)
DataFitter.fit(fixed,line,'')
checks.add([id:'FIXED_PARAMETER_WITH_BOUND',pass:fixed.isFitValid()&&fixed.getParameter(0)==0.5d&&Math.abs(fixed.getParameter(1)-2d)<1e-5d&&fixed.getNDF()==11,
    offset:fixed.getParameter(0),slope:fixed.getParameter(1),ndf:fixed.getNDF(),valid:fixed.isFitValid()])

Map<String,List<Integer>> waves=[:]
waves.first_eligible_peak=[300,300,300,300,1200,900,700,600,500,400,350]+([300]*19)
waves.final_sample_peak=([300]*28)+[400,2000]
waves.repeated_maximum=([300]*8)+[400,1600,1600,1500,1400,1300,1200,1100,1000,900,800,700,600,500,400,350]+([300]*6)
waves.saturated_plateau=[300,300,300,300,500,1000,2000,3700,3700,3700,2500,1600,800,400]+([300]*16)
waves.each{name,raw->
    short[] samples=raw as short[]
    def pulse=new ModeAHDC().extract(null,61,0L,0L,samples)[0]
    def field=pulse.class.getDeclaredField('binMax');field.setAccessible(true)
    int peak=field.getInt(pulse)
    double threshold=0.5d*pulse.adcMax
    int crossing=-1;double slope=0d
    for(int i=0;i<peak;i++) {
        if(samples[i]<threshold&&samples[i+1]>=threshold&&samples[i+1]<3600) {
            crossing=i;slope=samples[i+1]-samples[i]
        } else if(i>0&&samples[i]<threshold&&samples[i+1]>=threshold) {
            crossing=i;slope=samples[i]-samples[i-1]
        }
    }
    double expected=crossing<0?4d:4d+48d*(slope==0d?crossing:crossing+(threshold-samples[crossing])/slope)
    boolean pass=pulse.pedestal==300f&&peak>=0&&peak<samples.length&&crossing>=0&&threshold<3600&&
        Math.abs(pulse.leadingEdgeTime-expected)<2e-4d
    if(name=='first_eligible_peak')pass=pass&&peak==4&&crossing==3
    if(name=='final_sample_peak')pass=pass&&peak==29&&crossing==28
    if(name=='repeated_maximum')pass=pass&&peak==9
    if(name=='saturated_plateau')pass=pass&&pulse.wftype==1
    checks.add([id:'WAVEFORM_'+name.toUpperCase(),pass:pass,peak_bin:peak,crossing_interval_start:crossing,
        pedestal:pulse.pedestal,threshold:threshold,leading_edge_ns:pulse.leadingEdgeTime,expected_ns:expected,wf_type:pulse.wftype])
}
Map result=[scope:'Independent edge regression of combined reconstruction, fitting and pipeline overlays; no detector events.',
    all_pass:checks.every{it.pass},checks:checks]
new File(args[0]).text=JsonOutput.prettyPrint(JsonOutput.toJson(result))+'\n'
savedOut.println(JsonOutput.prettyPrint(JsonOutput.toJson(result)))
if(!result.all_pass)System.exit(1)

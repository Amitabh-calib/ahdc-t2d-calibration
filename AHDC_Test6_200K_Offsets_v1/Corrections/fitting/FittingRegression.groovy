/* Test6 isolated GROOT correction regression.
 * Every expected result is an API or mathematical contract, unchanged between
 * the native and corrected JVMs. Fixtures are generated here; no detector rows,
 * earlier fit tables or previous audit outputs enter these tests.
 */
import groovy.json.JsonOutput
import org.jlab.groot.data.GraphErrors
import org.jlab.groot.data.H2F
import org.jlab.groot.fitter.DataFitter
import org.jlab.groot.fitter.FitterFunction
import org.jlab.groot.fitter.ParallelSliceFitter
import org.jlab.groot.math.F1D
import org.jlab.groot.math.UserParameter
import java.util.concurrent.atomic.AtomicLong
import java.util.concurrent.atomic.AtomicReference

// A test-only constant objective which requests one nested native quiet fit.
// All actual minimization and the constant function remain native. This model
// exists only to exercise the correction's explicit unsupported-recursion guard.
class NestedQuietProbeModel extends F1D {
    final F1D inner
    final GraphErrors innerData
    volatile boolean attempted=false
    volatile String guardMessage=''
    NestedQuietProbeModel(F1D inner,GraphErrors data) {
        super('outer_nested_fixture','[level]',-0.5d,12.0d)
        this.inner=inner;this.innerData=data
        setParameter(0,1.0d)
    }
    @Override double evaluate(double x) {
        if(!attempted) {
            attempted=true
            try{DataFitter.fit(inner,innerData,'Q')}
            catch(IllegalStateException failure){guardMessage=failure.getMessage();throw failure}
        }
        return super.evaluate(x)
    }
}

class FittingCorrectionChecks {
    static void control(boolean ok, String description) {
        if (!ok) throw new IllegalStateException('CONTROL FAILED: '+description)
    }
    static Map result(String id, boolean pass, Object expected, Object observed, Map controls=[:]) {
        [id:id,contract_pass:pass,expected:expected,observed:observed,controls_pass:true,controls:controls]
    }
    static GraphErrors constantData(String name, int n, double y) {
        GraphErrors graph=new GraphErrors(name)
        for(int i=0;i<n;i++) graph.addPoint(i,y,0.0d,1.0d)
        graph
    }
    static F1D constant(String name,int n,double seed) {
        F1D f=new F1D(name,'[level]',-0.5d,(double)n)
        f.setParameter(0,seed)
        f
    }
    static Map ndf() {
        GraphErrors g=new GraphErrors('twelve_exact_points')
        for(int i=0;i<12;i++)g.addPoint(i,2.0d+0.75d*i,0.0d,1.0d)
        F1D f=new F1D('fixed_offset','[offset]+[slope]*x',-0.5d,12.0d)
        f.setParStep(0,0.0d)
        double chi2=new FitterFunction(f,g,'').getChi2([2.0d,0.75d] as double[],'')
        F1D other=new F1D('two_free','[offset]+[slope]*x',-0.5d,12.0d)
        new FitterFunction(other,g,'').getChi2([2.0d,0.75d] as double[],'')
        control(chi2==0 && other.getNDF()==10,'Exact objective and 12 minus 2 free parameters')
        result('GROOT_FIXED_NDF',f.getNDF()==11,11,f.getNDF(),[chi2:chi2,both_free_ndf:other.getNDF()])
    }
    static Map limits() {
        GraphErrors negative=constantData('negative_data',12,-2.0d)
        F1D wide=constant('wide_lower',12,0.5d)
        wide.setParLimits(0,0.0d,Double.MAX_VALUE)
        DataFitter.fit(wide,negative,'')
        F1D narrow=constant('finite_lower',12,0.5d)
        narrow.setParLimits(0,0.0d,25.0d)
        DataFitter.fit(narrow,negative,'')
        F1D free=constant('free_control',12,0.5d)
        DataFitter.fit(free,negative,'')
        control(wide.isFitValid() && narrow.isFitValid() && free.isFitValid(), 'Three native Minuit fits finish VALID')
        control(narrow.getParameter(0)>=0 && Math.abs(free.getParameter(0)+2.0d)<1e-4d, 'Ordinary bound and unconstrained minimum at native stopping precision')
        result('GROOT_WIDE_BOUND',wide.getParameter(0)>=0.0d,'level >= 0',wide.getParameter(0),
            [wide_native_valid:wide.isFitValid(),finite_bound:narrow.getParameter(0),unbounded:free.getParameter(0)])
    }
    static H2F histogram(String name,int columns) {
        H2F h=new H2F(name,columns,0.0d,5.0d*columns,51,-2.55d,2.55d)
        for(int col=0;col<columns;col++)for(int bin=0;bin<51;bin++) {
            double x=-2.55d+(bin+0.5d)*0.1d
            h.setBinContent(col,bin,1.0d+Math.round(45.0d*Math.exp(-0.5d*Math.pow((x-0.15d)/0.45d,2.0d))))
        }
        h
    }
    static ParallelSliceFitter slices(H2F h, boolean manual=true) {
        ParallelSliceFitter p=new ParallelSliceFitter(h)
        p.setBackgroundOrder(ParallelSliceFitter.NO_BG)
        p.setFitMode('RN')
        p.setMinEvents(10)
        if(manual)p.setRange(-2.55d,2.55d)
        p.setNthreads(2)
        p.setShowProgress(false)
        p
    }
    static List<Double> coordinates(ParallelSliceFitter p) {
        GraphErrors g=p.getMeanSlices()
        (0..<g.getDataSize(0)).collect{g.getDataX(it)}
    }
    static Map binRange() {
        List<Double> expected=[7.5d,12.5d,17.5d]
        ParallelSliceFitter combined=slices(histogram('combined',5))
        combined.setBinRange(1,4)
        combined.fitSlicesX(1)
        ParallelSliceFitter separate=slices(histogram('separate',5))
        separate.setMinBin(1);separate.setMaxBin(4)
        separate.fitSlicesX(1)
        List<Double> observed=coordinates(combined),other=coordinates(separate)
        control(other==expected,'Separate native bin selectors agree with [1,4)')
        result('GROOT_PSF_BIN_RANGE',observed==expected,expected,observed,[separate_setters:other])
    }
    static Map reuse() {
        ParallelSliceFitter reused=slices(histogram('reuse',3))
        reused.fitSlicesX(1)
        List<Double> first=coordinates(reused)
        reused.fitSlicesX(1)
        List<Double> second=coordinates(reused)
        ParallelSliceFitter fresh=slices(histogram('fresh',3))
        fresh.fitSlicesX(1)
        List<Double> other=coordinates(fresh)
        control(first==[2.5d,7.5d,12.5d] && other==first,'First call and independently constructed fitter')
        result('GROOT_PSF_REUSE',second==other,other,second,[first:first,fresh:other])
    }
    static F1D pole(String name,boolean bounded) {
        F1D f=new F1D(name,'1.0/([a]-[p])',-0.5d,8.0d)
        f.setParameter(0,1.0d);f.setParameter(1,0.9999d);f.setParStep(1,0.0d)
        if(bounded)f.setParLimits(0,0.99995d,1.00005d)
        f
    }
    static Map capture(F1D f,GraphErrors g,String option='') {
        ByteArrayOutputStream bytes=new ByteArrayOutputStream()
        PrintStream previous=System.err,captured=new PrintStream(bytes,true,'UTF-8')
        String thrown=''
        try {
            System.setErr(captured)
            try{DataFitter.fit(f,g,option)}catch(Exception ex){thrown=ex.toString()}
        }finally{System.setErr(previous);captured.close()}
        [thrown:thrown,stderr:bytes.toString('UTF-8')]
    }
    static Map validity() {
        F1D f=pole('previous_valid',true)
        DataFitter.fit(f,constantData('successful_data',8,f.evaluate(0.0d)),'')
        control(f.isFitValid() && f.getParameter(0)==1.0d,'First finite bounded fit is VALID')
        f.parameter(0).setFree()
        Map error=capture(f,constantData('failing_domain',8,2.0d))
        F1D fresh=pole('fresh_failure',false)
        Map other=capture(fresh,constantData('fresh_domain',8,2.0d))
        control(error.stderr.contains('Division by zero') && other.stderr.contains('Division by zero') && !fresh.isFitValid(),
            'Intentional scanner pole is reached in both failing fits; fresh status is INVALID')
        result('GROOT_STALE_VALIDITY',!f.isFitValid(),false,f.isFitValid(),
            [error_is_controlled_division_by_zero:true,fresh_valid:fresh.isFitValid(),failing_a:f.getParameter(0)])
    }
    static Map reparse() {
        F1D changed=new F1D('changed','[offset]+[slope]*x',0.0d,10.0d)
        changed.parse('[offset]')
        List<String> names=[]
        for(int i=0;i<changed.getNPars();i++) {names.add(changed.parameter(i).name());changed.setParameter(i,1.0d)}
        Map error=capture(changed,constantData('reparsed',10,3.0d))
        F1D fresh=new F1D('fresh','[offset]',0.0d,10.0d)
        fresh.setParameter(0,1.0d)
        DataFitter.fit(fresh,constantData('fresh',10,3.0d),'')
        control(fresh.isFitValid() && fresh.getNPars()==1 && Math.abs(fresh.getParameter(0)-3.0d)<1e-5d,
            'New native function fits the new expression')
        boolean pass=names==['offset'] && changed.isFitValid() && Math.abs(changed.getParameter(0)-fresh.getParameter(0))<1e-10d
        result('GROOT_REPARSE_PARAMETERS',pass,[parameters:['offset'],valid:true,level:3.0d],
            [parameters:names,valid:changed.isFitValid(),level:changed.getParameter(0)],
            [fresh_value:fresh.getParameter(0),native_error:error.stderr.readLines().find{it.contains('duplicate name')}])
    }
    static Map multiply() {
        UserParameter p=new UserParameter('limits',0.0d)
        p.setLimits(-3.0d,5.0d);p.multLimits(1.5d)
        // Expected is this native API's existing formula, not a new expansion convention.
        List<Double> expected=[-11.0d,13.0d],actual=[p.min(),p.max()]
        result('GROOT_MULTIPLY_LIMITS',actual==expected,expected,actual,[original:[-3.0d,5.0d],range:8.0d,midpoint:1.0d,factor:1.5d])
    }
    static Map chi2() {
        GraphErrors g=new GraphErrors('alternating')
        for(int i=0;i<10;i++)g.addPoint(i,i%2==0?2.0d:4.0d,0.0d,1.0d)
        F1D f=constant('constant',10,2.5d)
        DataFitter.fit(f,g,'')
        double saved=f.getChiSquare(),level=f.getParameter(0)
        double analytic=10.0d+10.0d*(level-3.0d)*(level-3.0d)
        double recomputed=new FitterFunction(f,g,'').getChi2([level] as double[],'')
        control(f.isFitValid() && Math.abs(level-3.0d)<1e-6d && Math.abs(analytic-recomputed)<1e-12d,
            'Closed-form residual sum and unchanged native objective agree at returned values')
        result('GROOT_RETURNED_CHI2',saved==recomputed,recomputed,saved,[level:level,analytic:analytic,difference:saved-recomputed])
    }
    static Map quiet() {
        PrintStream originalOut=System.out,originalErr=System.err
        boolean previousFlag=DataFitter.FITPRINTOUT
        Thread a=null,b=null
        Map observed=[:]
        try {
            F1D serial=constant('serial',12,1.0d)
            DataFitter.fit(serial,constantData('serial',12,3.0d),'Q')
            control(serial.isFitValid() && System.out.is(originalOut) && System.err.is(originalErr),'Serial Q restores stream identities')
            GraphErrors ga=constantData('concurrentA',50000,3.0d),gb=constantData('concurrentB',500000,3.0d)
            F1D fa=constant('fitA',50000,1.0d),fb=constant('fitB',500000,1.0d)
            AtomicLong endA=new AtomicLong(),endB=new AtomicLong()
            AtomicReference<Throwable> errorA=new AtomicReference<>(),errorB=new AtomicReference<>()
            AtomicReference<PrintStream> incomingB=new AtomicReference<>()
            a=new Thread({try{DataFitter.fit(fa,ga,'Q')}catch(Throwable ex){errorA.set(ex)}finally{endA.set(System.nanoTime())}} as Runnable,'fit-A')
            b=new Thread({incomingB.set(System.out);try{DataFitter.fit(fb,gb,'Q')}catch(Throwable ex){errorB.set(ex)}finally{endB.set(System.nanoTime())}} as Runnable,'fit-B')
            a.setDaemon(true);b.setDaemon(true);a.start()
            long until=System.nanoTime()+5_000_000_000L
            while(System.out.is(originalOut) && a.isAlive() && System.nanoTime()<until)Thread.onSpinWait()
            PrintStream redirected=System.out
            boolean firstRedirect=!redirected.is(originalOut) && a.isAlive()
            b.start();a.join(15000L);b.join(15000L)
            boolean joined=!a.isAlive() && !b.isAlive()
            boolean order=endA.get()>0L && endA.get()<endB.get()
            boolean overlappingEntry=incomingB.get()!=null && incomingB.get().is(redirected)
            observed=[workers_finished:joined,first_redirection_seen:firstRedirect,
                concurrent_entry_seen:overlappingEntry,first_finished_first:order,
                stdout_restored:System.out.is(originalOut),stderr_restored:System.err.is(originalErr),
                valid:[fa.isFitValid(),fb.isFitValid()],values:[fa.getParameter(0),fb.getParameter(0)],
                errors:[errorA.get()?.toString(),errorB.get()?.toString()]]
            control(joined && errorA.get()==null && errorB.get()==null && fa.isFitValid() && fb.isFitValid(), 'Concurrent callers finish native fits')
            control(firstRedirect && overlappingEntry && order,'Observed overlap and completion order, required to test the race')
            result('GROOT_QUIET_CONCURRENCY',observed.stdout_restored && observed.stderr_restored,
                [stdout_restored:true,stderr_restored:true],observed,[serial_stream_control:true,schedule_established:true])
        }finally{
            if((a==null||!a.isAlive())&&(b==null||!b.isAlive())) {
                System.setOut(originalOut);System.setErr(originalErr);DataFitter.FITPRINTOUT=previousFlag
            }
        }
    }
    static Map unchangedControls() {
        UserParameter original=new UserParameter('copy',3.0d)
        original.setLimits(0.0d,6.0d);original.setStep(0.0d);original.setError(0.25d)
        UserParameter copy=original.getCopy()
        control(copy.getStep()==0.0001d && copy.error()==0.0d && copy.value()==3.0d,
            'Unclassified parameter-copy behavior deliberately remains native')
        List<Map> scales=[]
        for(double s:[1.0d,2.0e-6d,1.0e-7d]) {
            GraphErrors g=new GraphErrors('units_control')
            for(int n=0;n<10;n++)g.addPoint(n,s*(1.0d+3.0d*n),0.0d,s)
            F1D f=new F1D('scaled','[a]+[b]*x',-0.5d,10.0d)
            double value=new FitterFunction(f,g,'').getChi2([2.0d*s,3.0d*s] as double[],'')
            scales.add([scale:s,chi2:value,ndf:f.getNDF()])
        }
        control(Math.abs(scales[0].chi2-10.0d)<1e-10d && Math.abs(scales[1].chi2-10.0d)<1e-10d && scales[2].chi2==0.0d,
            'Unclassified absolute small-error cutoff remains native')
        Map shapes=[:]
        for(String kind:['Gaussian','Cauchy']) {
            String expression=kind=='Gaussian'?'[amplitude]*gaus(x,[center],[width])':'[amplitude]/(1+((x-[center])/[width])^2)'
            F1D truth=new F1D('known_'+kind,expression,-3.0d,3.0d)
            truth.setParameters([7.0d,0.35d,0.6d] as double[])
            GraphErrors g=new GraphErrors('shape_'+kind)
            for(int i=0;i<=60;i++) {
                double x=-3.0d+0.1d*i
                g.addPoint(x,truth.evaluate(x),0.0d,0.05d)
            }
            F1D fit=new F1D('fit_'+kind,expression,-3.01d,3.01d)
            fit.setParameters([6.0d,0.1d,0.7d] as double[])
            DataFitter.fit(fit,g,'')
            List<Double> values=(0..<3).collect{fit.getParameter(it)}
            control(fit.isFitValid() && Math.abs(values[0]-7.0d)<0.001d && Math.abs(values[1]-0.35d)<0.001d && Math.abs(values[2]-0.6d)<0.001d,
                'Native '+kind+' Minuit fit recovers the independently initialized known function')
            shapes[kind]=[parameters:values,errors:(0..<3).collect{fit.parameter(it).error()},native_valid:fit.isFitValid(),ndf:fit.getNDF()]
        }
        [copy:[step:copy.getStep(),error:copy.error(),value:copy.value()],small_error:scales,unbounded_shape_controls:shapes]
    }
    static Map supplementary() {
        // API controls that a bound fix must preserve: constructor, one-sided
        // upper bound, fixed parameter, and removal of previously set bounds.
        Map values=[:]
        for(String kind:['constructor','upper','freed','fixed']) {
            GraphErrors g=constantData(kind,12,kind=='upper'?2.0d:-2.0d)
            F1D f=constant(kind,12,0.5d)
            if(kind=='constructor') {
                // Func1D exposes an addParameter(UserParameter) API. Build the
                // equivalent function via its native parameter object state.
                UserParameter p=new UserParameter('limited',0.5d,0.0d,25.0d)
                values.constructor_limited=p.isLimited()
                f.setParLimits(0,p.min(),p.max())
            }
            if(kind=='upper') { f.setParameter(0,-0.5d);f.setParLimits(0,-Double.MAX_VALUE,0.0d) }
            if(kind=='freed') {f.setParLimits(0,0.0d,25.0d);f.parameter(0).setFree()}
            if(kind=='fixed') {
                f=new F1D('one_fixed_one_free','[level]+[slope]*x',-0.5d,12.0d)
                f.setParameter(0,0.5d);f.setParameter(1,1.0d);f.setParStep(0,0.0d)
                g=new GraphErrors('line_with_fixed_intercept')
                for(int i=0;i<12;i++)g.addPoint(i,0.5d+2.0d*i,0.0d,1.0d)
            }
            DataFitter.fit(f,g,'')
            values[kind]=[value:f.getParameter(0),native_valid:f.isFitValid(),ndf:f.getNDF()]
        }
        values
    }
    static Map recursiveQuietGuard() {
        PrintStream originalOut=System.out,originalErr=System.err
        Map outcomes=[:]
        for(String outerMode:['','Q']) {
            F1D inner=constant('inner_quiet',12,1.0d)
            inner.setFitValid(true) // Prove the guard invalidates prior success.
            NestedQuietProbeModel outer=new NestedQuietProbeModel(inner,constantData('inner_data',12,3.0d))
            AtomicReference<Throwable> escaped=new AtomicReference<>()
            Thread worker=new Thread({
                try{DataFitter.fit(outer,constantData('outer_data',12,3.0d),outerMode)}
                catch(Throwable failure){escaped.set(failure)}
            } as Runnable,'nested-quiet-guard-control')
            worker.setDaemon(true);worker.start();worker.join(5000L)
            boolean finished=!worker.isAlive()
            Map state=[worker_finished:finished,timeout_ms:5000,attempted:outer.attempted,
                inner_valid:inner.isFitValid(),outer_valid:outer.isFitValid(),
                inner_value:inner.getParameter(0),outer_value:outer.getParameter(0),
                guard_message:outer.guardMessage,escaped_error:escaped.get()?.toString(),
                stdout_restored:System.out.is(originalOut),stderr_restored:System.err.is(originalErr)]
            outcomes[outerMode==''?'ordinary_to_quiet':'quiet_to_quiet']=state
            if(!finished)return [pass:false,scope:'Explicit unsupported recursion guard; not an additional native defect.',cases:outcomes]
            boolean streams=state.stdout_restored&&state.stderr_restored
            boolean correct=outerMode=='' ? (outer.guardMessage.contains('Recursive Q fitting inside a non-Q DataFitter call is unsupported')&&!inner.isFitValid()&&!outer.isFitValid()) :
                (outer.guardMessage==''&&inner.isFitValid()&&outer.isFitValid()&&Math.abs(inner.getParameter(0)-3.0d)<1e-4d&&Math.abs(outer.getParameter(0)-3.0d)<1e-4d)
            if(!streams||escaped.get()!=null||!correct)return [pass:false,scope:'Explicit unsupported recursion guard; not an additional native defect.',cases:outcomes]
        }
        [pass:true,scope:'Explicit unsupported recursion guard; not an additional native defect.',cases:outcomes]
    }
}

if(args.length!=2 || !(args[0] in ['native','corrected']))throw new IllegalArgumentException('Usage: FittingRegression.groovy native|corrected output.json')
String mode=args[0]
Map<String,Closure> checks=[
    GROOT_FIXED_NDF:{FittingCorrectionChecks.ndf()},
    GROOT_WIDE_BOUND:{FittingCorrectionChecks.limits()},
    GROOT_PSF_BIN_RANGE:{FittingCorrectionChecks.binRange()},
    GROOT_PSF_REUSE:{FittingCorrectionChecks.reuse()},
    GROOT_STALE_VALIDITY:{FittingCorrectionChecks.validity()},
    GROOT_REPARSE_PARAMETERS:{FittingCorrectionChecks.reparse()},
    GROOT_MULTIPLY_LIMITS:{FittingCorrectionChecks.multiply()},
    GROOT_RETURNED_CHI2:{FittingCorrectionChecks.chi2()},
    GROOT_QUIET_CONCURRENCY:{FittingCorrectionChecks.quiet()}
]
List<Map> results=[]
checks.each{id,test ->
    try{results.add((Map)test.call())}
    catch(Throwable ex){results.add([id:id,contract_pass:false,controls_pass:false,error:ex.toString()]);ex.printStackTrace()}
}
Map unchanged=FittingCorrectionChecks.unchangedControls()
Map extra=FittingCorrectionChecks.supplementary()
boolean expectation=mode=='corrected'
boolean all=results.size()==9 && results.every{it.controls_pass && it.contract_pass==expectation}
if(mode=='corrected') {
    all=all && extra.constructor_limited && extra.constructor.native_valid && extra.constructor.value>=0 &&
        extra.upper.native_valid && extra.upper.value<=0 && extra.freed.native_valid && Math.abs(extra.freed.value+2)<1e-4 &&
        extra.fixed.native_valid && extra.fixed.value==0.5d && extra.fixed.ndf==11
}
Map recursion=mode=='corrected'?FittingCorrectionChecks.recursiveQuietGuard():[status:'NOT_APPLICABLE_TO_UNMODIFIED_NATIVE',scope:'Guard protects the correction lock; not a newly counted native defect.']
if(mode=='corrected')all=all&&recursion.pass
Map origins=[:]
[DataFitter,FitterFunction,ParallelSliceFitter,F1D,UserParameter,org.freehep.math.minuit.MnMigrad,org.jlab.groot.math.FunctionFactory].each{c ->
    origins[c.name]=c.protectionDomain.codeSource?.location?.toString()
}
Map report=[mode:mode,all_expected:all,runtime:System.getProperty('java.runtime.version'),class_origins:origins,
    checks:results,unchanged_observations:unchanged,supplementary:extra,recursive_quiet_guard:recursion,
    scope:'Controlled native fitting fixtures; these are not measured incidences in the 400K detector events.']
File output=new File(args[1]);output.parentFile?.mkdirs();output.setText(JsonOutput.prettyPrint(JsonOutput.toJson(report))+'\n','UTF-8')
results.each{println((it.controls_pass?(it.contract_pass?'CONTRACT_PASS':'CONTRACT_FAIL'):'TEST_ERROR')+' | '+it.id)}
println('FITTING_REGRESSION '+mode+' | all_expected='+all+' | '+output.canonicalPath)
if(!all)System.exit(2)

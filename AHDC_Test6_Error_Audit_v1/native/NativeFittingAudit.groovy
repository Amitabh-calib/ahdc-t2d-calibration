/* Fresh Test6 native fitting audit.
 * This module constructs its own synthetic fixtures. It reads no old test
 * results, no detector HIPO, and no calibration table. It calls the unchanged
 * GROOT classes; no fitter or objective is replaced or subclassed.
 */
import org.jlab.groot.data.GraphErrors
import org.jlab.groot.data.H2F
import org.jlab.groot.fitter.DataFitter
import org.jlab.groot.fitter.FitterFunction
import org.jlab.groot.fitter.ParallelSliceFitter
import org.jlab.groot.math.F1D
import org.jlab.groot.math.UserParameter
import java.util.concurrent.atomic.AtomicLong
import java.util.concurrent.atomic.AtomicReference

class NativeFittingAudit {
    static final String ORIGIN='https://github.com/gavalian/groot/blob/4ea0f2a829bf0a0e3393062b895174890d4c53f2/src/main/java/org/jlab/groot/'

    static void requireControl(boolean pass, String description) {
        if(!pass) throw new IllegalStateException(description)
    }

    static Map record(String id, String title, String status, Object expected,
                      Object observed, String scope, String source, Map details=[:]) {
        [id:id,title:title,status:status,expected:expected,observed:observed,
         scope:scope,source:ORIGIN+source,details:details]
    }

    static GraphErrors constantData(String name, int count, double ordinate) {
        GraphErrors data=new GraphErrors(name)
        for(int n=0;n<count;n++) data.addPoint((double)n,ordinate,0.0d,1.0d)
        return data
    }

    static F1D constantModel(String name, int count, double seed) {
        F1D model=new F1D(name,'[level]',-0.5d,(double)count)
        model.setParameter(0,seed)
        return model
    }

    static Map evaluateFixedDegreesOfFreedom() {
        GraphErrors data=new GraphErrors('nine_measurements')
        for(int n=0;n<9;n++) data.addPoint(n,4.0d-0.25d*n,0.0d,1.0d)
        F1D model=new F1D('fixed_intercept','[intercept]+[slope]*x',-0.5d,9.0d)
        model.setParStep(0,0.0d)
        double objective=new FitterFunction(model,data,'').getChi2([4.0d,-0.25d] as double[],'')
        F1D control=new F1D('both_free','[intercept]+[slope]*x',-0.5d,9.0d)
        new FitterFunction(control,data,'').getChi2([4.0d,-0.25d] as double[],'')
        requireControl(objective==0.0d && control.getNDF()==7,'Exact line and two-free-parameter control')
        return record('GROOT_FIXED_NDF','Reported NDF counts a fixed parameter as fitted',
            model.getNDF()==7?'REPRODUCED':'NOT_REPRODUCED',8,model.getNDF(),
            'Native chi-square/NDF reporting. A fixed parameter does not consume a fitted degree of freedom; this test does not infer changed reconstruction.',
            'fitter/FitterFunction.java#L113-L114',
            [measurements:9,free_parameters:1,fixed_parameters:1,chi2:objective,control_two_free_ndf:control.getNDF()])
    }

    static Map evaluateWideLimits() {
        GraphErrors data=constantData('negative_measurements',12,-2.0d)
        F1D wide=constantModel('wide_bound',12,0.5d)
        wide.setParLimits(0,0.0d,Double.MAX_VALUE)
        DataFitter.fit(wide,data,'')
        F1D control=constantModel('finite_bound',12,0.5d)
        control.setParLimits(0,0.0d,25.0d)
        DataFitter.fit(control,data,'')
        requireControl(wide.isFitValid() && control.isFitValid() && control.getParameter(0)>=0.0d,
            'Both native minimizations complete VALID and the finite-bound control respects zero')
        return record('GROOT_WIDE_BOUND','A finite very large upper limit makes the lower limit disappear',
            wide.getParameter(0)<0.0d?'REPRODUCED':'NOT_REPRODUCED','level >= 0',wide.getParameter(0),
            'Native bound forwarding. ParallelSliceFitter requests this same [0,Double.MAX_VALUE] interval for sigma. Signed Gaussian width alone does not change its squared-width shape.',
            'fitter/DataFitter.java#L59-L67',
            [requested_limits:[0.0d,Double.MAX_VALUE],native_valid:wide.isFitValid(),
             control_limits:[0.0d,25.0d],control_parameter:control.getParameter(0),
             native_psf_bound_source:ORIGIN+'fitter/ParallelSliceFitter.java#L535-L538'])
    }

    static H2F histogramFixture(String name, int columns) {
        H2F histogram=new H2F(name,columns,0.0d,5.0d*columns,51,-2.55d,2.55d)
        for(int col=0;col<columns;col++) for(int row=0;row<51;row++) {
            double y=-2.55d+(row+0.5d)*0.1d
            int entries=1+(int)Math.round(45.0d*Math.exp(-0.5d*Math.pow((y-0.15d)/0.45d,2.0d)))
            histogram.setBinContent(col,row,(double)entries)
        }
        return histogram
    }

    static ParallelSliceFitter configuredSlices(H2F histogram) {
        ParallelSliceFitter fitter=new ParallelSliceFitter(histogram)
        fitter.setBackgroundOrder(ParallelSliceFitter.NO_BG)
        fitter.setFitMode('RN')
        fitter.setMinEvents(10)
        fitter.setRange(-2.55d,2.55d)
        fitter.setNthreads(1)
        fitter.setShowProgress(false)
        return fitter
    }

    static List<Double> coordinates(ParallelSliceFitter fitter) {
        GraphErrors points=fitter.getMeanSlices()
        List<Double> x=[]
        for(int n=0;n<points.getDataSize(0);n++) x.add(points.getDataX(n))
        return x
    }

    static Map evaluateSliceRange() {
        ParallelSliceFitter combined=configuredSlices(histogramFixture('five_columns',5))
        combined.setBinRange(1,4)
        combined.fitSlicesX(1)
        ParallelSliceFitter separate=configuredSlices(histogramFixture('range_control',5))
        separate.setMinBin(1)
        separate.setMaxBin(4)
        separate.fitSlicesX(1)
        List<Double> expected=[7.5d,12.5d,17.5d]
        List<Double> got=coordinates(combined),control=coordinates(separate)
        requireControl(control==expected,'Separate native range setters select exactly bins 1,2,3')
        return record('GROOT_PSF_BIN_RANGE','The combined bin-range setter changes the wrong automatic-range flags',
            got==[2.5d,7.5d,12.5d,17.5d,22.5d]?'REPRODUCED':'NOT_REPRODUCED',expected,got,
            'Native optional bin-selection API. A workflow that uses all bins without setBinRange does not exercise this defect.',
            'fitter/ParallelSliceFitter.java#L272-L277',
            [requested_bin_start:1,requested_bin_end_exclusive:4,separate_setters_control:control])
    }

    static Map evaluateSliceReuse() {
        ParallelSliceFitter reused=configuredSlices(histogramFixture('three_columns',3))
        reused.fitSlicesX(1)
        List<Double> first=coordinates(reused)
        reused.fitSlicesX(1)
        List<Double> second=coordinates(reused)
        ParallelSliceFitter independent=configuredSlices(histogramFixture('fresh_control',3))
        independent.fitSlicesX(1)
        List<Double> control=coordinates(independent)
        requireControl(first==[2.5d,7.5d,12.5d] && control==first,'First native call and fresh-instance control')
        return record('GROOT_PSF_REUSE','A second fit retains and repeats jobs and results from the first fit',
            second.size()==9?'REPRODUCED':'NOT_REPRODUCED',control,second,
            'Reusing one ParallelSliceFitter. Fresh instances per histogram avoid this state-retention path.',
            'fitter/ParallelSliceFitter.java#L372-L420',[first_call:first,second_call_points:second.size()])
    }

    static F1D poleModel(String name, boolean bounded) {
        F1D model=new F1D(name,'1.0/([a]-[p])',-0.5d,8.0d)
        model.setParameter(0,1.0d)
        model.setParameter(1,0.9999d)
        model.setParStep(1,0.0d)
        if(bounded) model.setParLimits(0,0.99995d,1.00005d)
        return model
    }

    static Map capturedFit(F1D model, GraphErrors data) {
        ByteArrayOutputStream bytes=new ByteArrayOutputStream()
        PrintStream previous=System.err, capture=new PrintStream(bytes,true,'UTF-8')
        String escaped=''
        try {
            System.setErr(capture)
            try { DataFitter.fit(model,data,'') } catch(Exception failure) { escaped=failure.toString() }
        } finally { System.setErr(previous); capture.close() }
        return [escaped:escaped,message:bytes.toString('UTF-8')]
    }

    static Map evaluateFailureValidity() {
        F1D reused=poleModel('initially_successful',true)
        GraphErrors first=constantData('first_finite_data',8,reused.evaluate(0.0d))
        DataFitter.fit(reused,first,'')
        requireControl(reused.isFitValid() && reused.getParameter(0)==1.0d && Double.isFinite(reused.evaluate(0.0d)),
            'Bounded initial native fit produces a finite VALID function at a=1')
        double before=reused.getParameter(0)
        reused.parameter(0).setFree() // Keep the expression and parameter values unchanged.
        GraphErrors second=constantData('second_finite_data',8,2.0d)
        Map failure=capturedFit(reused,second)
        String evaluationFailure=''
        try { reused.evaluate(0.0d) } catch(Exception badValue) { evaluationFailure=badValue.toString() }
        F1D fresh=poleModel('fresh_failure_control',false)
        Map control=capturedFit(fresh,constantData('control_finite_data',8,2.0d))
        requireControl(failure.message.contains('Division by zero') && control.message.contains('Division by zero') && !fresh.isFitValid(),
            'Native scanner encountered the controlled pole; fresh-function control remains INVALID')
        boolean bad=failure.escaped=='' && reused.isFitValid() && reused.getParameter(0)!=before && evaluationFailure!=''
        return record('GROOT_STALE_VALIDITY','A failed native fit changes parameters into a pole but keeps the earlier VALID flag',
            bad?'REPRODUCED':'NOT_REPRODUCED','Report failure or invalidate the mutated current fit.',
            [before_a:before,after_a:reused.getParameter(0),native_valid:reused.isFitValid(),
             error_propagated:failure.escaped!='',evaluation_error:evaluationFailure,
             second_graph_holds_failed_function:second.getFunction().is(reused)],
            'Controlled mathematical-domain failure on eight finite data points. The pole is intentional test input; the defect is retaining VALID after a failed attempt mutates the function. Fresh functions avoid stale status.',
            'fitter/DataFitter.java#L105-L115',
            [fixed_p:0.9999d,second_data_y:2.0d,second_data_ey:1.0d,no_null_input:true,
             fresh_failure_valid:fresh.isFitValid(),native_error:failure.message.readLines().find{it.contains('ArithmeticException')}])
    }

    static Map evaluateReparse() {
        F1D changed=new F1D('changed_expression','[offset]+[slope]*x',0.0d,10.0d)
        changed.parse('[offset]')
        List<String> names=[]
        for(int n=0;n<changed.getNPars();n++) { names.add(changed.parameter(n).name()); changed.setParameter(n,1.0d) }
        Map failure=capturedFit(changed,constantData('changed_expression_data',10,3.0d))
        F1D fresh=new F1D('new_expression_control','[offset]',0.0d,10.0d)
        fresh.setParameter(0,1.0d)
        DataFitter.fit(fresh,constantData('fresh_expression_data',10,3.0d),'')
        requireControl(fresh.getNPars()==1 && fresh.isFitValid() && Math.abs(fresh.getParameter(0)-3.0d)<1e-5d,
            'Fresh new-expression native minimization control')
        return record('GROOT_REPARSE_PARAMETERS','Changing an expression leaves duplicate parameters that prevent fitting',
            names==['offset','slope','offset'] && failure.message.contains('duplicate name: offset') && !changed.isFitValid()?'REPRODUCED':'NOT_REPRODUCED',
            [expression:'[offset]',parameters:['offset'],native_fit_valid:true],
            [expression:changed.getExpression(),parameters:names,native_fit_valid:changed.isFitValid(),
             native_error:failure.message.readLines().find{it.contains('duplicate name')}],
            'Public F1D.parse re-use. Constructing a fresh function instead avoids this path.',
            'math/F1D.java#L90-L106',[fresh_control_value:fresh.evaluate(2.0d),fresh_control_native_valid:fresh.isFitValid()])
    }

    static Map evaluateLimitExpansion() {
        UserParameter parameter=new UserParameter('test',0.5d)
        parameter.setLimits(-3.0d,5.0d)
        parameter.multLimits(1.5d)
        // Follow this source method's own calculation, not an assumed factor convention.
        List<Double> calculated=[-11.0d,13.0d],observed=[parameter.min(),parameter.max()]
        return record('GROOT_MULTIPLY_LIMITS','Computed replacement parameter limits are discarded',
            observed==[-3.0d,5.0d]?'REPRODUCED':'NOT_REPRODUCED',calculated,observed,
            'Optional parameter-limit API. The method computes local pMin/pMax instead of storing its object fields.',
            'math/UserParameter.java#L63-L69',[starting_limits:[-3.0d,5.0d],factor:1.5d,source_midpoint:1.0d,source_range:8.0d])
    }

    static Map evaluateReturnedChiSquare() {
        GraphErrors data=new GraphErrors('ten_alternating_values')
        for(int n=0;n<10;n++) data.addPoint(n,n%2==0?2.0d:4.0d,0.0d,1.0d)
        F1D model=constantModel('one_constant',10,2.5d)
        DataFitter.fit(model,data,'')
        double saved=model.getChiSquare(),parameter=model.getParameter(0)
        int savedNdf=model.getNDF()
        double exact=10.0d+10.0d*Math.pow(parameter-3.0d,2.0d)
        double recomputed=new FitterFunction(model,data,'').getChi2([parameter] as double[],'')
        double difference=saved-recomputed
        requireControl(model.isFitValid() && Math.abs(parameter-3.0d)<1e-6d && Math.abs(recomputed-exact)<1e-12d,
            'VALID native fit agrees with the closed-form sum of ten squared residuals')
        boolean inconsistent=Math.abs(difference)>1e-8d && Math.abs(difference)>1000000.0d*Math.ulp(recomputed)
        return record('GROOT_RETURNED_CHI2','Saved chi-square does not describe the returned parameter values',
            inconsistent?'REPRODUCED':'NOT_REPRODUCED',recomputed,saved,
            'Fit-result reporting. The final parameters can be correct while the attached chi-square is left from another optimizer evaluation. This test does not show worse tracks or altered fit parameters.',
            'fitter/DataFitter.java#L83-L94',
            [native_valid:model.isFitValid(),returned_parameter:parameter,analytic_chi2:exact,
             native_recomputed_chi2:recomputed,difference:difference,ulp_at_chi2:Math.ulp(recomputed),
             saved_ndf:savedNdf,recomputed_ndf:model.getNDF(),
             update_source:ORIGIN+'fitter/FitterFunction.java#L54-L64'])
    }

    static Map observeParameterCopy() {
        UserParameter original=new UserParameter('fixed',3.0d)
        original.setLimits(0.0d,6.0d)
        original.setStep(0.0d)
        original.setError(0.25d)
        UserParameter copied=original.getCopy()
        return record('GROOT_COPY_FIXED_PARAMETER','A parameter copy loses fixed-step and saved-error state','OBSERVED_BEHAVIOUR',
            [source_step:original.getStep(),source_error:original.error()],
            [copy_step:copied.getStep(),copy_error:copied.error(),copy_value:copied.value(),copy_limits:[copied.min(),copied.max()]],
            'Not counted as a proved bug: the API does not document that getCopy must retain every field. No old result is used in this fixture.',
            'math/UserParameter.java#L97-L101',[classification:'COPY_CONTRACT_UNRESOLVED'])
    }

    static Map observeSmallErrors() {
        List<Map> cases=[]
        for(double scale:[1.0d,2.0e-6d,1.0e-7d]) {
            GraphErrors data=new GraphErrors('scaled_measurements')
            for(int n=0;n<10;n++) data.addPoint(n,scale*(1.0d+3.0d*n),0.0d,scale)
            F1D model=new F1D('scaled_line','[offset]+[slope]*x',-0.5d,10.0d)
            double objective=new FitterFunction(model,data,'').getChi2([2.0d*scale,3.0d*scale] as double[],'')
            cases.add([scale:scale,chi2:objective,ndf:model.getNDF()])
        }
        requireControl(Math.abs(cases[0].chi2-10.0d)<1e-10d && Math.abs(cases[1].chi2-10.0d)<1e-10d,
            'Ordinary and above-cutoff controls give the same finite dimensionless residual sum')
        return record('GROOT_SMALL_ERROR_CUTOFF','Nonzero uncertainties below an absolute cutoff are silently excluded','OBSERVED_BEHAVIOUR',
            'The mathematical residual sum is 10 for every common rescaling of model, y, and EY.',cases,
            'Measured numerical limitation, not included in the proved-defect count. Source explicitly applies EY squared > 1e-12; whether that undocumented policy is intended requires an API decision. This is not a measured 400K incidence test.',
            'fitter/FitterFunction.java#L91-L108',[classification:'NUMERICAL_SELECTION_POLICY_INTENT_UNRESOLVED',cutoff_error_squared:1e-12d])
    }

    static Map evaluateQuietConcurrency() {
        PrintStream originalOut=System.out,originalErr=System.err
        boolean oldPrintout=DataFitter.FITPRINTOUT
        Thread first=null,second=null
        boolean joined=false
        Map observations=[:]
        String status='INCONCLUSIVE'
        try {
            F1D serial=constantModel('quiet_serial_control',12,1.0d)
            DataFitter.fit(serial,constantData('quiet_serial_data',12,3.0d),'Q')
            requireControl(serial.isFitValid() && System.out.is(originalOut) && System.err.is(originalErr),
                'Serial Q call preserves the original output and error streams')
            GraphErrors dataA=constantData('quiet_A',50000,3.0d)
            GraphErrors dataB=constantData('quiet_B',500000,3.0d)
            F1D modelA=constantModel('quiet_model_A',50000,1.0d)
            F1D modelB=constantModel('quiet_model_B',500000,1.0d)
            AtomicReference<Throwable> failureA=new AtomicReference<>(),failureB=new AtomicReference<>()
            AtomicReference<PrintStream> incomingB=new AtomicReference<>()
            AtomicLong finishedA=new AtomicLong(0L),finishedB=new AtomicLong(0L)
            first=new Thread({
                try { DataFitter.fit(modelA,dataA,'Q') } catch(Throwable t) { failureA.set(t) }
                finally { finishedA.set(System.nanoTime()) }
            } as Runnable,'native-quiet-A')
            second=new Thread({
                incomingB.set(System.out)
                try { DataFitter.fit(modelB,dataB,'Q') } catch(Throwable t) { failureB.set(t) }
                finally { finishedB.set(System.nanoTime()) }
            } as Runnable,'native-quiet-B')
            // The enclosing driver must also bound this child JVM's lifetime.
            // Daemon workers avoid keeping a timed-out diagnostic child alive.
            first.setDaemon(true);second.setDaemon(true)
            first.start()
            long deadline=System.nanoTime()+5_000_000_000L
            while(System.out.is(originalOut) && first.isAlive() && System.nanoTime()<deadline) Thread.onSpinWait()
            PrintStream firstRedirected=System.out
            boolean sawFirstRedirect=!firstRedirected.is(originalOut) && first.isAlive()
            second.start()
            first.join(15000L);second.join(15000L)
            joined=!first.isAlive() && !second.isAlive()
            boolean aThenB=finishedA.get()>0L && finishedA.get()<finishedB.get()
            boolean bCapturedA=incomingB.get()!=null && incomingB.get().is(firstRedirected)
            boolean outputRestored=System.out.is(originalOut),errorRestored=System.err.is(originalErr)
            boolean controls=joined && failureA.get()==null && failureB.get()==null && modelA.isFitValid() && modelB.isFitValid()
            boolean schedule=sawFirstRedirect && bCapturedA && aThenB
            observations=[workers_finished:joined,native_valid:[modelA.isFitValid(),modelB.isFitValid()],
                worker_errors:[failureA.get()?.toString(),failureB.get()?.toString()],
                observed_first_redirection:sawFirstRedirect,second_entered_with_first_stream:bCapturedA,
                first_finished_before_second:aThenB,stdout_restored:outputRestored,stderr_restored:errorRestored,
                final_stdout_is_first_private_stream:System.out.is(firstRedirected)]
            if(controls && schedule) status=(!outputRestored || !errorRestored)?'REPRODUCED':'NOT_REPRODUCED'
            observations.schedule_established=schedule
            observations.controls_passed=controls
        } finally {
            // Do not race against still-running native workers. The separate
            // process runner owns the backstop timeout if they have not ended.
            if((first==null || !first.isAlive()) && (second==null || !second.isAlive())) {
                System.setOut(originalOut);System.setErr(originalErr);DataFitter.FITPRINTOUT=oldPrintout
                observations.probe_restored_global_streams=true
            } else observations.probe_restored_global_streams=false
        }
        return record('GROOT_QUIET_CONCURRENCY','Overlapping quiet fits can leave process output redirected',status,
            [stdout_restored:true,stderr_restored:true],observations,
            'Conditional concurrency counterexample for Q mode only. A result is called REPRODUCED only after overlap and completion ordering are observed. Otherwise it is INCONCLUSIVE. RN/RNV/V fitting does not request Q.',
            'fitter/DataFitter.java#L32-L50',
            [restore_source:ORIGIN+'fitter/DataFitter.java#L105-L115',no_native_class_override:true,
             scheduling:'Native workloads plus observed stream identity and completion order; no forced thread suspension or stopping.',
             process_requirement:'Run this module in an isolated child JVM with a parent timeout.'])
    }

    static List<Map> run() {
        List<Map> output=[]
        Map<String,Closure> checks=[
            GROOT_FIXED_NDF:{evaluateFixedDegreesOfFreedom()},
            GROOT_WIDE_BOUND:{evaluateWideLimits()},
            GROOT_PSF_BIN_RANGE:{evaluateSliceRange()},
            GROOT_PSF_REUSE:{evaluateSliceReuse()},
            GROOT_STALE_VALIDITY:{evaluateFailureValidity()},
            GROOT_REPARSE_PARAMETERS:{evaluateReparse()},
            GROOT_MULTIPLY_LIMITS:{evaluateLimitExpansion()},
            GROOT_RETURNED_CHI2:{evaluateReturnedChiSquare()},
            GROOT_COPY_FIXED_PARAMETER:{observeParameterCopy()},
            GROOT_SMALL_ERROR_CUTOFF:{observeSmallErrors()},
            GROOT_QUIET_CONCURRENCY:{evaluateQuietConcurrency()}
        ]
        checks.each { id,check ->
            try { output.add((Map)check.call()) }
            catch(Throwable failure) {
                output.add([id:id,title:id,status:'TEST_ERROR',expected:'Native fixture and its controls complete.',
                    observed:failure.toString(),scope:'No verdict: test prerequisite or execution failed.',source:ORIGIN])
            }
        }
        return output
    }
}

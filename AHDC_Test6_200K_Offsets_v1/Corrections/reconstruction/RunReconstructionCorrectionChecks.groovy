import groovy.json.JsonOutput
import org.apache.commons.math3.linear.ArrayRealVector
import org.apache.commons.math3.linear.MatrixUtils
import org.jlab.clas.pdg.PDGDatabase
import org.jlab.clas.pdg.PhysicsConstants
import org.jlab.geom.base.ConstantProvider
import org.jlab.geom.detector.alert.AHDC.AlertDCFactory
import org.jlab.geom.detector.alert.AHDC.AlertDCDetector
import org.jlab.geom.prim.Line3D
import org.jlab.geom.prim.Point3D
import org.jlab.rec.ahdc.AHDCCluster.AHDCCluster
import org.jlab.rec.ahdc.DocaCluster.DocaCluster
import org.jlab.rec.ahdc.DocaCluster.DocaClusterRefiner
import org.jlab.rec.ahdc.HelixFit.HelixFitJava
import org.jlab.rec.ahdc.Hit.Hit
import org.jlab.rec.ahdc.KalmanFilter.KFitter
import org.jlab.rec.ahdc.KalmanFilter.KalmanFilter
import org.jlab.rec.ahdc.KalmanFilter.RadialKFHit
import org.jlab.rec.ahdc.KalmanFilter.RadialSurfaceKFHit
import org.jlab.rec.ahdc.KalmanFilter.MaterialMap
import org.jlab.rec.ahdc.KalmanFilter.Propagator
import org.jlab.rec.ahdc.KalmanFilter.RungeKutta4
import org.jlab.rec.ahdc.PreCluster.PreCluster
import org.jlab.rec.ahdc.PreCluster.PreClusterFinder
import org.jlab.rec.alert.AI.GNNPrediction
import org.jlab.rec.alert.Track.Track
import org.jlab.rec.alert.Track.TrackCandidate

/**
 * Fresh correction checks. Both runs use this identical test source: first the
 * official JARs, then isolated corrected classes before those same JARs.
 * PASS requires the corrected mathematical/API contract AND positive controls.
 * This macro does not read an old audit, an old result, or detector event banks.
 * Synthetic fixtures prove specific contracts, not overall detector efficiency.
 */
class ReconstructionCorrectionChecks {
    static final List<List<Integer>> LAYERS = [[1,1],[2,1],[2,2],[3,1],[3,2],[4,1],[4,2],[5,1]]
    static boolean close(double a, double b, double atol=1e-8d) {
        Double.isFinite(a) && Double.isFinite(b) && Math.abs(a-b)<=atol
    }
    static boolean finite(Collection values) { values.every{Double.isFinite(((Number)it).doubleValue())} }
    static Map check(String id, String contract, Closure test) {
        Map item=[id:id,contract:contract]
        try {
            item.putAll(test())
            item.status=(item.contract_pass && item.controls_pass)?'PASS':'FAIL'
        } catch (Throwable e) {
            item.status='TEST_ERROR'; item.exception=e.toString()
            item.stack=e.stackTrace.take(8).collect{it.toString()}
        }
        println "${item.status} | ${id}"
        return item
    }
    static double[][] helixPoints() {
        (0..<9).collect{i->
            double a=0.36d+0.06d*i
            [84d*Math.sin(a),84d*(1d-Math.cos(a)),-8d+84d*a/Math.tan(Math.toRadians(55d))] as double[]
        } as double[][]
    }
    static List<DocaCluster> docaPoints(double[][] points, boolean sameGroup=false) {
        (0..<points.length).collect{i->new DocaCluster(points[i][0],points[i][1],points[i][2],1d,11,sameGroup?0:i)}
    }
    static Map fitValues(def f) {
        [radius:f.get_Rho(),theta_deg:f.get_Theta(),phi_deg:f.get_Phi(),z:f.get_Z0(),
         px:f.get_px(),py:f.get_py(),pz:f.get_pz(),path:f.get_path(),chi2:f.get_Chi2()]
    }
    static AlertDCDetector detector(double rotation=0d) {
        ConstantProvider constants=[
            hasConstant:{String p->p.startsWith('/geometry/alert/ahdc/')},
            length:{String p->p.contains('wire_alignment')?576:8},
            getInteger:{String p,int i->0},
            getDouble:{String p,int i->p.contains('layer_alignment')?rotation:0d}
        ] as ConstantProvider
        new AlertDCFactory().createDetectorCLAS(constants)
    }
    static Hit hit(AlertDCDetector geom,int id,int sl,int layer,int wire,double doca=0.75d) {
        Hit h=new Hit(id,sl,layer,wire,doca,1700d,110d)
        h.setWirePosition(geom);h.setADC(1700d);h.setToT(120d)
        h
    }
    static PreCluster pc(Hit h) {new PreCluster(new ArrayList<Hit>([h]))}
    static List<AHDCCluster> component(List<Hit> h) {
        def method=GNNPrediction.getDeclaredMethod('buildSuperlayerClusters',List)
        method.setAccessible(true)
        (List<AHDCCluster>)method.invoke(null,h as Object)
    }
    static double twist(Line3D l) {
        double d=Math.atan2(l.end().y(),l.end().x())-Math.atan2(l.origin().y(),l.origin().x())
        Math.atan2(Math.sin(d),Math.cos(d))
    }
    static Map componentCase(AlertDCDetector d,double doca,Set<Integer> omitted=[] as Set) {
        List<Hit> h=[]
        for(int i=0;i<LAYERS.size();i++) {
            if(!omitted.contains(i)) h.add(hit(d,i+1,LAYERS[i][0],LAYERS[i][1],1,doca))
        }
        List<AHDCCluster> c=component(h)
        def refined=DocaClusterRefiner.buildRefinedClusters(c)
        def f=new HelixFitJava().helix_fit_with_doca_selection(refined,1)
        List<Integer> retained=c.collectMany{it.get_PreClusters_list()}.collectMany{it.get_hits_list()}.collect{it.getId()}
        List<List<Integer>> pairs=c.collect{cl->cl.get_PreClusters_list().collect{p->10*p.get_Super_layer()+p.get_Layer()}}
        List<Double> twistGaps=c.findAll{it.get_PreClusters_list().size()==2}.collect{cl->
            def p=cl.get_PreClusters_list()
            twist(p[0].get_hits_list()[0].getLine())-twist(p[1].get_hits_list()[0].getLine())
        }
        [input_hits:h.size(),cluster_count:c.size(),layer_pairs:pairs,cluster_z:c.collect{it.get_Z()},
         all_cluster_coordinates_finite:c.every{finite([it.get_X(),it.get_Y(),it.get_Z()])},
         all_refined_coordinates_finite:refined.every{finite([it.get_X(),it.get_Y(),it.get_Z()])},
         retained_ids:retained,input_ids:h.collect{it.getId()},twist_differences:twistGaps,
         each_input_hit_retained_once:retained.size()==h.size() && retained.toSet()==h.collect{it.getId()}.toSet(),
         seed:fitValues(f)]
    }
    static List<Double> classDoubles(Class type) {
        DataInputStream s=new DataInputStream(type.getResourceAsStream('/'+type.name.replace('.','/')+'.class'))
        List<Double> v=[]
        try {
            if(Integer.toUnsignedLong(s.readInt())!=3405691582L) throw new IOException('bad class magic')
            s.readUnsignedShort();s.readUnsignedShort();int count=s.readUnsignedShort(),i=1
            while(i<count) {
                int tag=s.readUnsignedByte();i++
                switch(tag) {
                    case 1:s.readUTF();break
                    case 3:case 4:s.skipBytes(4);break
                    case 5:s.readLong();i++;break
                    case 6:v.add(s.readDouble());i++;break
                    case 7:case 8:case 16:case 19:case 20:s.skipBytes(2);break
                    case 9:case 10:case 11:case 12:case 17:case 18:s.skipBytes(4);break
                    case 15:s.skipBytes(3);break
                    default:throw new IOException('unknown class constant tag '+tag)
                }
            }
        } finally {s.close()}
        v
    }
    static Track straightTrack(boolean corrupt=false) {
        List<Hit> h=[]
        def field=Hit.getDeclaredField('wireLine');field.setAccessible(true)
        for(int i=0;i<8;i++) {
            Hit w=new Hit(i+1,1,1,i+1,0.7d,1200d,90d);w.setADC(1200d)
            if(!(corrupt && i==0)) field.set(w,new Line3D(32d+4*i,0.7d,-180d,32d+4*i,0.7d,160d))
            h.add(w)
        }
        Track t=new Track(new TrackCandidate(new ArrayList<Hit>(h)))
        t.set_trackId(corrupt?17:29)
        t.setPositionAndMomentumVec([0d,0d,-3d,400d,0d,200d] as double[])
        RadialKFHit beam=new RadialKFHit(0d,0d,-3d)
        beam.setMeasurementNoise(MatrixUtils.createRealDiagonalMatrix([0.09d,1e10d,64d] as double[]))
        t.setBeamlineHit(beam)
        t
    }
    static List<Map> run() {
        List<Map> r=[]
        def geom=detector()
        r.add(check('AHDC_PATH_ANGLE_UNITS','Selected-helix path agrees with analytic arc length in millimetres.',{
            def f=new HelixFitJava().helix_fit_with_doca_selection(docaPoints(helixPoints()),1)
            double expected=168d*(Math.asin(70d/168d)-Math.asin(30d/168d))/Math.sin(Math.toRadians(55d))
            [contract_pass:close(f.get_path(),expected,0.01d),
             controls_pass:close(Math.abs(f.get_Rho()),84d,0.05d) && close(f.get_Theta(),55d,0.05d),
             expected_path_mm:expected,measured:fitValues(f)]
        }))
        r.add(check('AHDC_FALLBACK_ANGLE_UNITS','Fallback public angle and momentum units match the weighted public wrapper.',{
            double[][] p=helixPoints()
            def control=new HelixFitJava().HelixFitWeighted(p.length,p,null,1)
            def f=new HelixFitJava().helix_fit_with_doca_selection(docaPoints(p,true),1)
            [contract_pass:close(f.get_Theta(),control.get_Theta()) && close(f.get_Phi(),control.get_Phi()) && close(f.get_pz(),control.get_pz()),
             controls_pass:close(control.get_Theta(),55d,0.05d) && finite(fitValues(control).values()),
             weighted_control:fitValues(control),fallback:fitValues(f)]
        }))
        r.add(check('AHDC_HELIX_CHI2_OUTPUT','A deliberate z outlier yields the native positive residual sum, transported back to the caller.',{
            double[][] p=helixPoints(),clean=helixPoints();p[4][2]+=7.5d
            def f=new HelixFitJava().HelixFitWeighted(p.length,p,null,1)
            def control=new HelixFitJava().HelixFitWeighted(clean.length,clean,null,1)
            // One 7.5 mm central outlier on 9 equally spaced arc samples gives
            // exactly 50 mm^2 best linear-z SSE. Native wrapper divides by
            // npt-5=5 including its zero-z-weight beamline point. Keep native
            // normalization: the correction transports, rather than redefines,
            // the score. Transverse contribution is approximately zero.
            [contract_pass:close(f.get_Chi2(),10d,0.01d),
             controls_pass:finite([f.get_Rho(),f.get_Theta(),control.get_Chi2()]) && Math.abs(control.get_Chi2())<0.01d,
             expected_minimum_z_scatter_mm2:50d,native_score_expected:10d,
             perturbed_score:f.get_Chi2(),clean_score:control.get_Chi2()]
        }))
        r.add(check('AHDC_HELIX_NEGATIVE_X_AXIS','A finite negative-X/y=0 sample has the same fitted circle as an infinitesimal perturbation.',{
            double[][] exact=(0..<9).collect{i->double a=Math.PI+0.04d*i
                [30d+90d*Math.cos(a),90d*Math.sin(a),15d+90d*0.04d*i/Math.tan(Math.toRadians(57d))] as double[]} as double[][]
            exact[0][1]=0d
            double[][] near=exact.collect{it.clone()} as double[][];near[0][1]=1e-10d
            def f=new HelixFitJava().HelixFitWeighted(exact.length,exact,null,0)
            def control=new HelixFitJava().HelixFitWeighted(near.length,near,null,0)
            // Exercise both originally affected wrappers, and both signed zeros.
            def unweighted=new HelixFitJava().HelixFit(exact.length,exact,0)
            exact[0][1]=-0.0d
            def minusZero=new HelixFitJava().HelixFitWeighted(exact.length,exact,null,0)
            [contract_pass:[f,unweighted,minusZero].every{close(Math.abs(it.get_Rho()),90d,0.01d)},
             controls_pass:close(Math.abs(control.get_Rho()),90d,0.01d),
             exact_radius:f.get_Rho(),near_radius:control.get_Rho(),unweighted_radius:unweighted.get_Rho(),negative_zero_radius:minusZero.get_Rho()]
        }))
        r.add(check('AHDC_HIT_SORT_TRANSITIVITY','Natural wire ordering is antisymmetric and transitive across the full circular seam.',{
            def h=(1..47).collect{wire->hit(geom,wire,1,1,wire)}
            boolean transitive=true,antisymmetric=true
            for(int i=0;i<h.size();i++) for(int j=0;j<h.size();j++) {
                if(Integer.signum(h[i].compareTo(h[j])) != -Integer.signum(h[j].compareTo(h[i]))) antisymmetric=false
                for(int k=j+1;k<h.size();k++) if(h[i].compareTo(h[j])<0 && h[j].compareTo(h[k])<0 && h[i].compareTo(h[k])>=0) transitive=false
            }
            [contract_pass:transitive && antisymmetric && h[0].compareTo(h[46])<0,
             controls_pass:h.every{it.compareTo(it)==0} && h[0].getNbOfWires()==47,
             transitive:transitive,antisymmetric:antisymmetric,compare_first_last:h[0].compareTo(h[46])]
        }))
        r.add(check('AHDC_LR_ANGLE_WRAP','Signed LR residual is invariant under a rigid rotation across the atan2 seam.',{
            Hit base=hit(geom,1,1,1,1)
            Point3D mid=base.getLine().midpoint();double rad=Math.hypot(mid.x(),mid.y())
            double bx=mid.x()-2d*mid.y()/rad,by=mid.y()+2d*mid.x()/rad,bz=mid.z()
            Line3D link=base.getLine().distance(new Point3D(bx,by,bz))
            Point3D c=link.lerpPoint(base.getDoca()/link.length())
            double seam=180d-Math.toDegrees((Math.atan2(by,bx)+Math.atan2(c.y(),c.x()))/2d)
            def samples=[0d,20d,seam].collect{rotation->
                double a=Math.toRadians(rotation)
                Hit h=hit(detector(rotation),1,1,1,1)
                double[] s=[bx*Math.cos(a)-by*Math.sin(a),bx*Math.sin(a)+by*Math.cos(a),bz,350d,0d,160d] as double[]
                def f=new KFitter(new ArrayRealVector(s),MatrixUtils.createRealIdentityMatrix(6),null,null)
                [rotation:rotation,residual:f.residual(h),lr:f.residual_LR(h)]
            }
            [contract_pass:samples.every{close(it.lr as double,samples[0].lr as double)},
             controls_pass:samples.every{close(it.residual as double,samples[0].residual as double)} && Math.abs(samples[0].residual)>0.1d,
             samples:samples]
        }))
        r.add(check('AHDC_KALMAN_BATCH_EXCEPTION','A candidate exception is surfaced; incomplete event output cannot return as success.',{
            Track good=straightTrack(false)
            new KalmanFilter(PDGDatabase.getParticleById(2212),1).propagation(new ArrayList<Track>([good]),0d,false)
            Track bad=straightTrack(true),later=straightTrack(false)
            Throwable failure=null;boolean normal=false
            try {
                new KalmanFilter(PDGDatabase.getParticleById(2212),1).propagation(new ArrayList<Track>([bad,later]),0d,false)
                normal=true
            } catch(Throwable e) {failure=e}
            [contract_pass:!normal && failure instanceof IllegalStateException && failure.cause instanceof NullPointerException,
             controls_pass:Double.isFinite(good.get_path()) && good.get_path()>1d,
             good_track_path_mm:good.get_path(),returned_normally:normal,
             exception:failure?.toString(),cause:failure?.cause?.toString(),
             later_track_path_mm:later.get_path(),interpretation:'Failure visibility only: bad track is not recovered. Caller must stop the event/run.']
        }))
        r.add(check('AHDC_HALF_PI_CONSTANT','The loaded helix class contains pi/2 and no mistyped half-pi constant.',{
            def c=classDoubles(HelixFitJava)
            [contract_pass:c.contains(Math.PI/2d) && !c.contains(1.57074635d),
             controls_pass:c.size()>10,pi_over_two_present:c.contains(Math.PI/2d),old_literal_present:c.contains(1.57074635d)]
        }))
        r.add(check('AHDC_GNN_SAME_STEREO_PAIRING','Full native geometry components use four opposite-stereo groups and retain finite coordinates through DOCA fallback.',{
            def control=componentCase(geom,0.75d),problem=componentCase(geom,2.8d)
            List<Map> missing=(0..<8).collect{i->componentCase(geom,2.8d,[i] as Set)}
            def noFirstPair=componentCase(geom,2.8d,[0,1] as Set)
            def expectedPairs=[[11,21],[22,31],[32,41],[42,51]]
            boolean full=[control,problem].every{it.cluster_count==4 && it.layer_pairs==expectedPairs &&
                it.all_cluster_coordinates_finite && it.all_refined_coordinates_finite &&
                finite(it.seed.values()) && it.twist_differences.every{Math.abs(it)>0.5d}}
            boolean missingOkay=missing.every{it.cluster_count==4 && it.layer_pairs.count{it.size()==1}==1 &&
                it.all_cluster_coordinates_finite && it.all_refined_coordinates_finite && it.each_input_hit_retained_once}
            [contract_pass:full && missingOkay && noFirstPair.cluster_count==3 && noFirstPair.each_input_hit_retained_once && noFirstPair.all_cluster_coordinates_finite,
             controls_pass:[control,problem].every{it.each_input_hit_retained_once},
             control:control,counterexample_after_correction:problem,
             missing_single_layer:missing.collect{[pairs:it.layer_pairs,finite:it.all_cluster_coordinates_finite,retained_once:it.each_input_hit_retained_once]},
             missing_first_pair:[pairs:noFirstPair.layer_pairs,retained_once:noFirstPair.each_input_hit_retained_once],
             interpretation:'Official layer-pair policy reused; neural inference is not run by this fixture. Production yield must be measured.']
        }))
        r.add(check('AHDC_GNN_PRECLUSTER_SIZE','The largest available precluster is selected by its member-hit count.',{
            List<Hit> h=[];int id=0
            for(int wire:[1,18,19,20]) h.add(hit(geom,++id,2,1,wire))
            def pcf=new PreClusterFinder();pcf.findPreclusters(new ArrayList<Hit>(h))
            def groups=pcf.get_AHDCPreClusters().collect{[hits:it.get_hits_list().size(),detector_wires:it.get_Num_wire()]}
            h.add(hit(geom,++id,1,1,1));h.add(hit(geom,++id,5,1,1))
            def selected=component(h).collectMany{it.get_PreClusters_list()}.find{it.get_Super_layer()==2}
            def alone=component([18,19,20].collect{wire->hit(geom,wire,2,1,wire)})
                .collectMany{it.get_PreClusters_list()}.find{it.get_Super_layer()==2}
            [contract_pass:selected.get_hits_list().collect{it.getWireId()}==[18,19,20],
             controls_pass:groups.collect{it.hits}.sort()==[1,3] && groups.every{it.detector_wires==56d} && alone.get_hits_list().size()==3,
             available:groups,selected_wires:selected.get_hits_list().collect{it.getWireId()}]
        }))
        r.add(check('AHDC_CLUSTER_PHI_WRAP','Opposite-stereo cluster z is invariant under a common rotation.',{
            List<Map> samples=[0d,40d,270d].collect{rot->
                def d=detector(rot)
                def c=new AHDCCluster(pc(hit(d,1,1,1,1)),pc(hit(d,2,2,1,1)))
                [rotation:rot,x:c.get_X(),y:c.get_Y(),z:c.get_Z()]
            }
            [contract_pass:samples.every{close(it.z as double,samples[0].z as double,1e-7d)},
             controls_pass:samples.every{finite([it.x,it.y,it.z])} && close(samples[1].z as double,samples[0].z as double,1e-7d),
             samples:samples]
        }))
        r.add(check('AHDC_PRECLUSTER_COMPARE_ANTISYMMETRY','Natural precluster ordering reverses sign and sorts radius then azimuth.',{
            def inner=pc(hit(geom,1,1,1,1)),outer=pc(hit(geom,2,2,1,1))
            int forward=inner.compareTo(outer),reverse=outer.compareTo(inner)
            List<PreCluster> sorted=[outer,inner];Collections.sort(sorted)
            def sameRadiusA=pc(hit(geom,3,2,1,1)),sameRadiusB=pc(hit(geom,4,2,1,2))
            boolean phiOrder=Integer.signum(sameRadiusA.compareTo(sameRadiusB)) == Integer.signum(Double.compare(sameRadiusA.get_Phi(),sameRadiusB.get_Phi()))
            [contract_pass:forward<0 && reverse>0 && sorted[0].is(inner) && phiOrder,
             controls_pass:inner.compareTo(inner)==0 && outer.get_Radius()>inner.get_Radius(),
             compare_inner_outer:forward,compare_outer_inner:reverse,radii:sorted.collect{it.get_Radius()},same_radius_phi_order:phiOrder]
        }))
        r.add(check('AHDC_STRAGGLING_ENERGY_UNITS','Energy-straggling variance has consistent MeV units with no extra factor of 1000.',{
            def proton=PDGDatabase.getParticleById(2212)
            double[] initial=[10d,0d,4d,450d,80d,170d] as double[]
            def f=new KFitter(new ArrayRealVector(initial),MatrixUtils.createRealMatrix(6,6),
                new Propagator(new RungeKutta4(proton,6,[0d,0d,0d] as double[])),MaterialMap.generateMaterials())
            f.predict(new RadialSurfaceKFHit(20d),true)
            def s=f.getStepper(),P=f.getErrorCovarianceMatrix()
            double mass=proton.mass()*1000d,electron=PhysicsConstants.massElectron()*1000d
            double p=s.p(),E=Math.sqrt(p*p+mass*mass),tau=(E-mass)/mass
            double beta2=tau*(tau+2d)/Math.pow(tau+1d,2)
            double tmax=2d*electron*tau*(tau+2d)/(1d+2d*(tau+1d)*electron/mass+Math.pow(electron/mass,2))
            double expected=s.material.getDensity()*0.307075d*s.material.getZoverA()/beta2*tmax*(s.s/10d)*(1d-beta2/2d)
            double loss=Math.abs(s.dEdx),derivative=(E+loss)/Math.sqrt(Math.pow(E+loss,2)-mass*mass)
            double actual=(P.getEntry(3,3)+P.getEntry(4,4)+P.getEntry(5,5))/(derivative*derivative)
            [contract_pass:close(actual/expected,1d,1e-10d),
             controls_pass:finite([p,E,tmax,expected,actual]) && expected>0d && s.s>0d,
             expected_variance_MeV2:expected,actual_variance_MeV2:actual,ratio:actual/expected,
             path_mm:s.s,momentum_MeV:p,energy_loss_MeV:loss]
        }))
        r
    }
    static Object jsonSafe(Object x) {
        if(x instanceof Number && (x instanceof Double || x instanceof Float) && !Double.isFinite(x.doubleValue())) return x.toString()
        if(x instanceof Map)return x.collectEntries{k,v->[k,jsonSafe(v)]}
        if(x instanceof Collection)return x.collect{jsonSafe(it)}
        x
    }
}

String mode=args.length>0?args[0]:'corrected'
if(!(mode in ['native','corrected'])) throw new IllegalArgumentException('mode must be native or corrected')
File output=new File(args.length>1?args[1]:'Reconstruction_'+mode+'_Checks.json')
def classes=[HelixFitJava,Hit,KFitter,KalmanFilter,PreCluster,AHDCCluster,GNNPrediction]
def origins=classes.collectEntries{type->[type.name,type.protectionDomain.codeSource?.location?.toString()]}
def tests=ReconstructionCorrectionChecks.run()
Map report=[suite:'Test6 reconstruction correction contracts',mode:mode,java:System.getProperty('java.version'),
    detector_event_scan:false,neural_inference_executed:false,old_audit_or_result_loaded:false,
    native_jars_modified:false,class_origins:origins,counts:tests.countBy{it.status},checks:tests]
output.parentFile?.mkdirs()
output.text=JsonOutput.prettyPrint(JsonOutput.toJson(ReconstructionCorrectionChecks.jsonSafe(report)))+'\n'
println 'RESULT '+output.absolutePath
if(tests.any{it.status=='TEST_ERROR'} || (mode=='corrected' && tests.any{it.status!='PASS'})) System.exit(1)
if(mode=='native' && tests.any{it.status!='FAIL' || !it.controls_pass}) System.exit(2)
